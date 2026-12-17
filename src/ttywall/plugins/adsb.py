"""adsb plugin: aircraft from a local ADS-B decoder (docs/plugins/adsb.md).

Read-only: only ``GET <url>/data/aircraft.json`` (and, beside it, ``receiver.json`` and optionally ``stats.json``;
optionally ``GET <fr24feed_url>/monitor.json`` for the feeder's health). Aircraft are facts, not items; items are the
receiver and feeder health and emergency squawks. No latitude or longitude is ever published, logged or put in an
error (privacy rules of docs/plugins/adsb.md): positions become east/north kilometres relative to the receiver.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections import deque
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugins._adsb import (ALT_GROUND, ALT_UNKNOWN, EMERGENCY_CODES, EMERGENCY_SQUAWKS, F_EMERG, F_GROUND, F_INT,
                                   F_MIL, F_NOPOS, F_STALE, FT_M, MAX_AIRCRAFT, NM_KM, STALE_POSITION_S, AutoRange,
                                   ListWidget, StatsWidget, fmt_dist, dist_unit, from_dist, offset_km, polar_km,
                                   range_steps_km)
from ttywall.plugins._adsb_scope import RadarWidget
from ttywall.plugins._common import read_capped

SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"emergency": "warn", "feeder_down": "warn", "low_rate": "warn"}
MAX_BODY = 2 * 1024 * 1024
KNOWN_PATHS = ("/data/aircraft.json", "/tar1090/data/aircraft.json", "/skyaware/data/aircraft.json",
               "/dump1090-fa/data/aircraft.json", "/dump1090/data/aircraft.json")
NET_ERRORS = (ConnectionError, ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError)
_HEX = re.compile(r"^~?[0-9a-f]{1,6}$")


def _f(v: Any, lo: float, hi: float) -> float | None:
    """A finite number within [lo, hi], else None (a bool, text, NaN or an absurd value is 'not sent')."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) and lo <= v <= hi else None


def clean(v: Any, n: int) -> str:
    """Untrusted text from the feed: printable ASCII without spaces, at most ``n`` characters."""
    if not isinstance(v, str):
        return ""
    return "".join(c for c in v if "!" <= c <= "~")[:n]


def parse_location(text: str) -> tuple[float, float]:
    """``"lat,lon"`` in decimal degrees. The message never quotes the value."""
    try:
        a, b = (float(x) for x in text.strip().split(","))
    except ValueError:
        raise ValueError("the location secret must be 'lat,lon' in decimal degrees") from None
    if not (-90 <= a <= 90 and -180 <= b <= 180) or not (math.isfinite(a) and math.isfinite(b)):
        raise ValueError("the location secret is outside -90..90, -180..180")
    return a, b


class AdsbPlugin(Plugin):
    api = 1
    name = "adsb"
    title = "ADS-B aircraft"
    default_interval = 2.0
    secrets = {"location": "Receiver position as 'lat,lon' (only when the decoder reports no distances and no "
                           "position; it never leaves ttywall: positions are converted to km from it on arrival)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Decoder URL",
                    "description": "Base URL of readsb, dump1090-fa, tar1090 or PiAware, e.g. http://192.0.2.10/tar1090 "
                                   "(the plugin adds /data/aircraft.json unless the URL already ends in .json)",
                    "x-ttywall": {"order": 1}},
            "units": {"enum": ["aviation", "metric"], "default": "aviation", "title": "Units",
                      "description": "aviation: feet, knots, nautical miles; metric: metres, km/h, km",
                      "x-ttywall": {"order": 2}},
            "fr24feed_url": {"type": "string", "format": "uri", "title": "Flightradar24 feeder URL",
                             "description": "Optional, e.g. http://192.0.2.10:8754: reads monitor.json for the feeder's "
                                            "health only",
                             "x-ttywall": {"order": 3}},
            "max_range": {"type": "number", "minimum": 0, "title": "Ignore aircraft beyond",
                          "description": "Distance in nm (aviation) or km (metric); 0 keeps everything",
                          "x-ttywall": {"order": 4}},
            "hide_ground": {"type": "boolean", "default": False, "title": "Ignore aircraft on the ground",
                            "x-ttywall": {"order": 5}},
            "trail_points": {"type": "integer", "minimum": 0, "maximum": 30, "default": 6, "title": "Trail length",
                             "description": "Points kept per aircraft for the radar trails (0 = none)",
                             "x-ttywall": {"order": 6}},
            "trail_step": {"type": "number", "minimum": 1, "default": 10, "title": "Trail point every",
                           "x-ttywall": {"order": 7, "unit": "s"}},
            "alert_range": {"type": "number", "minimum": 0, "title": "Emergencies only within",
                            "description": "nm or km; 0 or empty = any distance (needs a position)",
                            "x-ttywall": {"order": 8, "advanced": True}},
            "min_message_rate": {"type": "number", "minimum": 0, "title": "Warn below messages per second",
                                 "description": "0 = off (an empty sky at night is normal)",
                                 "x-ttywall": {"order": 9, "advanced": True}},
            "quiet_after": {"type": "integer", "minimum": 0, "title": "Warn when no aircraft for",
                            "description": "Seconds; 0 = off", "x-ttywall": {"order": 10, "advanced": True, "unit": "s"}},
            "range_hold": {"type": "integer", "minimum": 0, "default": 60, "title": "Auto range changes after",
                           "description": "Seconds the radar's auto range must want another step before it changes",
                           "x-ttywall": {"order": 11, "advanced": True, "unit": "s"}},
            "use_stats": {"type": "boolean", "default": False, "title": "Read stats.json too",
                          "description": "Adds the decoder's one-minute peak signal to the stats widget",
                          "x-ttywall": {"order": 12, "advanced": True}},
            "stale_after": {"type": "integer", "minimum": 5, "default": 30, "title": "Feed stopped after",
                            "description": "Seconds the decoder's own clock (now) may stand still before the source "
                                           "counts as failed",
                            "x-ttywall": {"order": 13, "advanced": True, "unit": "s"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here (an emergency squawk is a warning by default: "
                                        "critical flashes the whole screen for something nobody in the house can act on)",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 14, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._home: tuple[float, float] | None = None  # from receiver.json, memory only
        self._home_retry = 0.0
        self._feed_now: float | None = None
        self._prev_feed_now: float | None = None
        self._feed_adv = 0.0
        self._msgs: float | None = None
        self._rate: float | None = None
        self._trails: dict[str, deque[tuple[float, float, float]]] = {}
        self._last_seen: dict[str, float] = {}
        self._count_series: deque[int] = deque(maxlen=90)
        self._rate_series: deque[float] = deque(maxlen=90)
        self._day = -1
        self._max_today = 0.0
        self._empty_since: float | None = None
        self._auto: AutoRange | None = None

    # ---- requests -------------------------------------------------------------------------------------------

    @staticmethod
    def _dirs(cfg: Mapping[str, Any]) -> tuple[str, str]:
        """(aircraft.json URL, the directory holding receiver.json and stats.json)."""
        base = str(cfg["url"]).rstrip("/")
        if base.lower().endswith(".json"):
            return base, base.rsplit("/", 1)[0]
        return base + "/data/aircraft.json", base + "/data"

    async def _get(self, ctx: Context, url: str, what: str) -> Any:
        async with ctx.http().get(url, headers={"Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"the decoder rejected the request for {what} (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"{what} answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, what)
        try:
            return json.loads(raw, parse_constant=lambda c: None)  # NaN and Infinity become "not sent"
        except ValueError:
            raise ValueError(f"{what} is not JSON") from None

    async def _home_position(self, ctx: Context, rj_url: str, now: float) -> tuple[float, float] | None:
        """receiver.json first (held in memory, retried every 10 minutes), then the location secret."""
        if self._home is None and now >= self._home_retry:
            self._home_retry = now + 600
            try:
                doc = await self._get(ctx, rj_url, "receiver.json")
                lat, lon = _f(doc.get("lat"), -90, 90), _f(doc.get("lon"), -180, 180)
                if lat is not None and lon is not None:
                    self._home = (lat, lon)
            except (AuthError, AttributeError, *NET_ERRORS):
                pass  # optional, and nothing here may name the URL
        if self._home is not None:
            return self._home
        loc = ctx.secret("location")
        return parse_location(loc) if loc else None

    # ---- poll -----------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        units = str(cfg.get("units") or "aviation")
        ac_url, data_dir = self._dirs(cfg)
        doc = await self._get(ctx, ac_url, "aircraft.json")
        if not isinstance(doc, dict) or not isinstance(doc.get("aircraft"), list):
            raise ValueError("aircraft.json has an unexpected layout")
        feed_now = _f(doc.get("now"), 0, 4e9)
        if feed_now is None:
            raise ValueError("aircraft.json has no usable 'now'")
        self._advance(now, feed_now, float(cfg.get("stale_after", 30)))
        msgs = _f(doc.get("messages"), 0, 1e15)
        self._rate_from(feed_now, msgs)
        raw: list[Any] = doc["aircraft"][: MAX_AIRCRAFT * 4]

        home = None
        if any(isinstance(a, dict) and "lat" in a and not ("r_dst" in a and "r_dir" in a) for a in raw):
            home = await self._home_position(ctx, data_dir + "/receiver.json", now)

        max_km = from_dist(float(cfg.get("max_range") or 0), units) or None
        recs = []
        for a in raw:
            r = self._read(a, home)
            if r is None:
                continue
            if cfg.get("hide_ground") and r["ground"]:
                continue
            if max_km and (r["pos"] is None or math.hypot(*r["pos"]) > max_km):
                continue
            recs.append(r)
        recs.sort(key=lambda r: (r["pos"] is None, math.hypot(*r["pos"]) if r["pos"] else 0.0, r["hex"]))
        recs = recs[:MAX_AIRCRAFT]

        facts = self._facts(cfg, units, now, recs, msgs)
        items = [self._feed_item(cfg, sev, now, recs, units)]
        items += self._emergencies(cfg, sev, recs, units)
        fr = await self._fr24(ctx, sev)
        if fr is not None:
            items.append(fr)
        if cfg.get("use_stats"):
            try:
                st = await self._get(ctx, data_dir + "/stats.json", "stats.json")
                peak = _f(((st.get("last1min") or {}).get("local") or {}).get("peak_signal"), -150, 50)
                if peak is not None:
                    facts["peak_signal"] = round(peak, 1)
            except (AuthError, AttributeError, *NET_ERRORS):
                pass
        return Snapshot(items=tuple(items), facts=facts)

    def _advance(self, now: float, feed_now: float, stale_after: float) -> None:
        """The decoder's own clock must advance; a clock that stands still means a decoder that has stopped."""
        if self._feed_now is None or feed_now != self._feed_now:
            self._feed_adv = now
        elif now - self._feed_adv > stale_after:
            raise ConnectionError("the decoder's aircraft.json has stopped updating")
        self._prev_feed_now, self._feed_now = self._feed_now, feed_now

    def _rate_from(self, feed_now: float, msgs: float | None) -> None:
        prev = self._prev_feed_now
        if msgs is not None and self._msgs is not None and prev is not None and feed_now > prev and msgs >= self._msgs:
            self._rate = (msgs - self._msgs) / (feed_now - prev)
        elif msgs is not None and self._msgs is not None and msgs < self._msgs:
            self._rate = None  # the decoder restarted
        if msgs is not None and (self._msgs is None or feed_now != prev):
            self._msgs = msgs

    @staticmethod
    def _read(a: Any, home: tuple[float, float] | None) -> dict[str, Any] | None:
        """One aircraft of aircraft.json as a record with east/north km, or None when it has no usable hex."""
        if not isinstance(a, dict):
            return None
        hx = clean(a.get("hex"), 7).lower()
        if not _HEX.match(hx):
            return None
        seen = _f(a.get("seen"), 0, 1e6)
        if seen is not None and seen > 60:
            return None
        pos: tuple[float, float] | None = None
        age = _f(a.get("seen_pos"), 0, 1e6) or 0.0
        rd, rr = _f(a.get("r_dst"), 0, 3000), _f(a.get("r_dir"), 0, 360)
        lat, lon = _f(a.get("lat"), -90, 90), _f(a.get("lon"), -180, 180)
        if rd is not None and rr is not None:
            pos = polar_km(rd * NM_KM, rr)  # the decoder's own distance and bearing: no coordinates needed
        elif lat is not None and lon is not None and home is not None:
            pos = offset_km(home[0], home[1], lat, lon)
        if pos is not None and age > 120:
            pos = None
        alt_raw = a.get("alt_baro", a.get("altitude"))
        ground = alt_raw == "ground"
        alt = ALT_GROUND if ground else _f(alt_raw, -2000, 100000)
        if alt is None:
            alt = _f(a.get("alt_geom"), -2000, 100000)
        sq = clean(a.get("squawk"), 4)
        emerg = str(a.get("emergency") or "").lower()
        db = _f(a.get("dbFlags"), 0, 255)
        db = int(db) if db is not None else 0
        return {
            "hex": hx, "flight": clean(a.get("flight"), 8), "type": clean(a.get("t"), 4).upper(),
            "reg": clean(a.get("r"), 10), "pos": pos, "age": age, "ground": ground,
            "alt": ALT_UNKNOWN if alt is None else int(round(alt)),
            "gs": _f(a.get("gs"), 0, 2000), "trk": _f(a.get("track"), 0, 360),
            "vs": _f(a.get("baro_rate", a.get("geom_rate")), -30000, 30000) or 0.0,
            "sq": int(sq) if sq.isdigit() and len(sq) == 4 else -1,
            "emerg": emerg if emerg in EMERGENCY_CODES else "", "mil": bool(db & 1), "int": bool(db & 2),
            "rssi": _f(a.get("rssi"), -150, 50)}

    def _facts(self, cfg: Mapping[str, Any], units: str, now: float, recs: list[dict[str, Any]],
               msgs: float | None) -> dict[str, Any]:
        trail_n, step = int(cfg.get("trail_points", 6)), float(cfg.get("trail_step", 10))
        tracks: list[float] = []
        names: list[str] = []
        trails: list[float] = []
        dists = []
        rssis = []
        for i, r in enumerate(recs):
            e, n = r["pos"] if r["pos"] else (0.0, 0.0)
            flags = (F_NOPOS if r["pos"] is None else 0) | (F_GROUND if r["ground"] else 0) | (F_MIL if r["mil"] else 0) \
                | (F_INT if r["int"] else 0) | (F_STALE if r["pos"] is not None and r["age"] > STALE_POSITION_S else 0)
            if r["sq"] in EMERGENCY_SQUAWKS or r["emerg"]:
                flags |= F_EMERG
            r["flags"] = flags
            tracks += [round(e, 2), round(n, 2), r["alt"], -1 if r["gs"] is None else round(r["gs"]),
                       -1 if r["trk"] is None else round(r["trk"]), round(r["vs"]), r["sq"], round(r["age"], 1), flags,
                       0 if r["rssi"] is None else round(r["rssi"], 1)]
            names.append(" ".join((r["hex"], r["flight"] or "-", r["type"] or "-", r["reg"] or "-")))
            if r["pos"] is not None:
                dists.append(math.hypot(e, n))
            if r["rssi"] is not None:
                rssis.append(r["rssi"])
            self._last_seen[r["hex"]] = now
            if trail_n and r["pos"] is not None:
                dq = self._trails.setdefault(r["hex"], deque(maxlen=trail_n))
                if not dq or now - dq[-1][0] >= step:
                    dq.append((now, e, n))
            tr = self._trails.get(r["hex"])
            if tr:
                for _, te, tn in tr:
                    trails += [i, round(te, 2), round(tn, 2)]
        for h in [h for h, t in self._last_seen.items() if now - t > 30]:  # gone: forget its trail
            self._last_seen.pop(h, None)
            self._trails.pop(h, None)

        day = int(now // 86400)
        if day != self._day:
            self._day, self._max_today = day, 0.0
        far = max(dists, default=None)
        if far is not None:
            self._max_today = max(self._max_today, far)
        if self._auto is None:
            self._auto = AutoRange(range_steps_km(units), float(cfg.get("range_hold", 60)))
        self._auto.hold = float(cfg.get("range_hold", 60))
        self._count_series.append(len(recs))
        if self._rate is not None:
            self._rate_series.append(round(self._rate, 1))
        facts: dict[str, Any] = {
            "kind": "adsb", "units": units, "count": len(recs), "with_position": len(dists),
            "max_range_today_km": round(self._max_today, 1),
            "count_series": list(self._count_series), "rate_series": list(self._rate_series),
            "range_auto_km": round(self._auto.update(now, dists), 1),
            "tracks": tracks, "names": "\n".join(names), "trails": trails}
        if far is not None:
            facts["max_range_km"] = round(far, 1)
        if self._rate is not None:
            facts["messages_per_s"] = round(self._rate, 1)
        if rssis:
            facts["rssi_best"] = round(max(rssis), 1)
        return facts

    def _feed_item(self, cfg: Mapping[str, Any], sev: Mapping[str, str], now: float, recs: list[dict[str, Any]],
                   units: str) -> Item:
        n = len(recs)
        if n:
            self._empty_since = None
        elif self._empty_since is None:
            self._empty_since = now
        detail = f"{n} aircraft" + (f", {self._rate:.0f} msg/s" if self._rate is not None else "")
        low = float(cfg.get("min_message_rate") or 0)
        quiet = float(cfg.get("quiet_after") or 0)
        if low and self._rate is not None and self._rate < low:
            return Item("receiver/feed", "ADS-B receiver", Severity.parse(sev["low_rate"]),
                        f"message rate {self._rate:.0f}/s is below {low:g}/s", labels={"kind": "adsb"})
        if quiet and self._empty_since is not None and now - self._empty_since > quiet:
            return Item("receiver/feed", "ADS-B receiver", Severity.parse(sev["low_rate"]),
                        f"no aircraft for {int(now - self._empty_since)} s", labels={"kind": "adsb"})
        return Item("receiver/feed", "ADS-B receiver", Severity.OK, detail, labels={"kind": "adsb"})

    @staticmethod
    def _emergencies(cfg: Mapping[str, Any], sev: Mapping[str, str], recs: list[dict[str, Any]], units: str) -> list[Item]:
        limit = from_dist(float(cfg.get("alert_range") or 0), units) or None
        out = []
        for r in recs:
            what = EMERGENCY_SQUAWKS.get(r["sq"]) or r["emerg"]
            if not what:
                continue
            d = math.hypot(*r["pos"]) if r["pos"] else None
            if limit and (d is None or d > limit):
                continue
            detail = (f"squawk {r['sq']} ({what})" if r["sq"] in EMERGENCY_SQUAWKS else f"{what} declared")
            if d is not None:
                detail += f", {fmt_dist(d, units)} {dist_unit(units)} away"
            out.append(Item(f"emergency/{r['hex']}", f"emergency {r['flight'] or r['hex']}",
                            Severity.parse(sev["emergency"]), detail, labels={"kind": "adsb"}))
        return out

    async def _fr24(self, ctx: Context, sev: Mapping[str, str]) -> Item | None:
        url = ctx.config.get("fr24feed_url")
        if not url:
            return None
        down = Severity.parse(sev["feeder_down"])
        try:
            d = await self._get(ctx, str(url).rstrip("/") + "/monitor.json", "monitor.json")
            if not isinstance(d, dict):
                raise ValueError("layout")
        except (AuthError, *NET_ERRORS):
            return Item("feeder/fr24", "FR24 feeder", down, "monitor.json not reachable", labels={"kind": "fr24"})
        status = clean(str(d.get("feed_status", "")), 20).lower()
        v = d.get("d11_map_size")  # monitor.json carries numbers as text
        n = _f(float(v) if isinstance(v, str) and v.strip().isdigit() else v, 0, 1e6)
        if status == "connected":
            return Item("feeder/fr24", "FR24 feeder", Severity.OK,
                        "connected" + (f", {int(n)} aircraft seen" if n is not None else ""), labels={"kind": "fr24"})
        return Item("feeder/fr24", "FR24 feeder", down, f"feed {status or 'state unknown'}", labels={"kind": "fr24"})

    async def test(self, ctx: Context) -> str:
        base = str(ctx.config["url"]).rstrip("/")
        if base.lower().endswith(".json"):
            cands = [("", base)]
        else:
            cands = [(p, base + p) for p in KNOWN_PATHS]
        for suffix, url in cands:
            try:
                doc = await self._get(ctx, url, "aircraft.json")
            except AuthError:
                raise
            except NET_ERRORS:
                continue
            if isinstance(doc, dict) and isinstance(doc.get("aircraft"), list):
                n = len(doc["aircraft"])
                hint = ""
                if suffix and suffix != KNOWN_PATHS[0]:
                    hint = f"; found at {suffix}: add {suffix[: -len('/data/aircraft.json')]} to the URL"
                return f"connected; {n} aircraft in view{hint}"
        raise ConnectionError("no aircraft.json answered on /data, /tar1090/data, /skyaware/data, /dump1090-fa/data "
                              "or /dump1090/data under that URL")


AdsbPlugin.widgets = {"list": ListWidget, "stats": StatsWidget, "radar": RadarWidget}

# page editor sizes in characters (docs/plugins.md, size_hints); the radar wants room: its list sits on the right from 110x20
ListWidget.size_hints = SizeHints((40, 8), (80, 20), None, "both")
StatsWidget.size_hints = SizeHints((40, 8), (80, 12), (160, 20), "both")
RadarWidget.size_hints = SizeHints((40, 12), (120, 40), None, "both")
