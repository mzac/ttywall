"""tides plugin: predicted high and low water and the tide curve for one place (docs/plugins/tides.md).

Read-only, GET only, a closed list of paths:

- ``noaa``: ``/api/prod/datagetter`` and ``/mdapi/prod/webapi/stations/<id>.json`` of NOAA CO-OPS;
- ``chs``: ``/api/v1/stations`` and ``/api/v1/stations/<id>/data`` of the Canadian Hydrographic Service (IWLS);
- ``model``: ``/v1/marine`` of Open-Meteo (a model estimate, not a tide table).

The predictions are fetched once a day and kept in the plugin state, so the wall keeps showing the right tides while
the network is down. The place of the ``model`` provider is the write-only secret ``location``: sent only to
Open-Meteo, never in facts, items, the saved state, logs or error texts. Not for navigation.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from urllib.parse import quote

import aiohttp

import ttywall.core.astro as astro
import ttywall.plugins._openmeteo as om
import ttywall.plugins._tides as td
from ttywall.plugins._tides_box import BoardPicture
from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREY, C_WHITE, C_YELLOW, ProblemsWidget, draw_big, fmt_age, notice,
                                     parse_location, private_url, read_capped)

PROVIDERS = ("noaa", "chs", "model")
BASE = {"noaa": "https://api.tidesandcurrents.noaa.gov", "chs": "https://api-iwls.dfo-mpo.gc.ca",
        "model": om.HOSTS["marine"]}
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
NOAA_DATUMS = ["MLLW", "MLW", "MSL", "MTL", "MHW", "MHHW", "NAVD", "STND", "IGLD", "LWD", "CRD"]
MAX_BYTES = 4_000_000
REFETCH = 86400.0          # predictions do not change: once a day
RETRY = 900.0              # after a failed fetch while the table still covers enough
NEEDED = 86400.0           # the table must reach this far ahead, else the failure is the source's
OBSERVE_EVERY = 600.0
OBSERVED_MAX_AGE = 3600.0
AGE_SHOWN = 36 * 3600.0    # widgets say how old the predictions are from here
TEN_DAYS = 8               # days fetched after today
CHS_NOTICE = ("This product is not to be used for navigation. This product was made by or for the User {user} and "
              "contains intellectual property (Data) of the Canadian Hydrographic Service of the Department of "
              "Fisheries and Oceans. The copyrights in the Data are and remain the property of His Majesty the King "
              "in Right of Canada and shall not be sold, licensed, leased, assigned or given to a third party. The "
              "incorporation of the Data in this product does not constitute an endorsement or an approval of this "
              "product by the Canadian Hydrographic Service, the Department of Fisheries and Oceans or His Majesty "
              "the King in Right of Canada.")
CREDITS = {"noaa": ("NOAA CO-OPS", "public domain", False),
           "chs": ("Canadian Hydrographic Service. Not to be used for navigation.", "CHS licence", True),
           "model": ("Open-Meteo.com (model estimate)", "CC BY 4.0", True)}


def _minute(t: float | None) -> int | None:
    return None if t is None else int(round(t / 60.0)) * 60


class TidesPlugin(Plugin):
    api = 1
    name = "tides"
    title = "Tides"
    category = "weather"
    summary = "High and low water and the tide curve: NOAA (US), CHS (Canada) or a model estimate."
    keywords = ("tide", "tides", "sea level", "noaa", "chs", "high water", "low water", "surf", "harbour", "moon")
    default_interval = 60.0
    page_scenes = ("tides",)
    secrets = {"location": "Only for provider model: the place as 'lat,lon' or a grid square (locator, such as "
                           "JJ00aa); write-only, sent only to Open-Meteo",
               "api_key": "Only for provider model: an Open-Meteo customer API key (needed for commercial use)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "provider": {"enum": list(PROVIDERS), "default": "noaa", "title": "Provider",
                         "description": "noaa: US tide stations. chs: Canada (the licence forbids commercial "
                                        "derivative products). model: Open-Meteo estimate anywhere, not a tide table",
                         "x-ttywall": {"order": 1, "notice": {
                             "values": ["chs"],
                             "text": "Canadian Hydrographic Service data: not for commercial derivative products, and "
                                     "not to be used for navigation"}}},
            "station": {"type": "string", "pattern": "^[A-Za-z0-9]{4,10}$", "title": "Station",
                        "description": "noaa: the station id (7 digits, from tidesandcurrents.noaa.gov). chs: the "
                                       "5 digit station code (from tides.gc.ca)", "x-ttywall": {"order": 2}},
            "name": {"type": "string", "maxLength": 40, "title": "Place name",
                     "description": "Empty: the station's name, or Tides for a model (never the coordinates)",
                     "x-ttywall": {"order": 3}},
            "datum": {"enum": NOAA_DATUMS, "default": "MLLW", "title": "Datum (NOAA)",
                      "description": "What heights are measured from. CHS uses chart datum, the model mean sea level",
                      "x-ttywall": {"order": 4}},
            "units": {"enum": ["metric", "imperial"], "default": "metric", "title": "Units",
                      "description": "metric: metres and C. imperial: feet and F", "x-ttywall": {"order": 5}},
            "timezone": {"type": "string", "default": "auto", "maxLength": 64, "title": "Time zone",
                         "description": "IANA name such as America/Halifax, or auto (the station's)",
                         "x-ttywall": {"order": 6}},
            "hour_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Hours",
                            "description": "inherit: 24h", "x-ttywall": {"order": 7}},
            "days": {"type": "integer", "minimum": 1, "maximum": 8, "default": 7, "title": "Days listed",
                     "description": "Days the table widget lists", "x-ttywall": {"order": 8}},
            "observations": {"type": "boolean", "default": False, "title": "Observed water level",
                             "description": "noaa and chs: also the measured level (noaa: and water temperature); "
                                            "preliminary data", "x-ttywall": {"order": 9}},
            "high_above": {"type": "number", "title": "Flag a high above",
                           "description": "In the source's unit. Unset: no high is ever a problem",
                           "x-ttywall": {"order": 10, "advanced": True}},
            "low_below": {"type": "number", "title": "Flag a low below",
                          "description": "In the source's unit. Unset: no low is ever a problem",
                          "x-ttywall": {"order": 11, "advanced": True}},
            "alert_hours": {"type": "integer", "minimum": 1, "maximum": 168, "default": 12, "title": "Flag ahead",
                            "description": "Highs and lows this far ahead are judged",
                            "x-ttywall": {"order": 12, "advanced": True, "unit": "hours"}},
            "alert_severity": {"enum": ["info", "warn"], "default": "info", "title": "Severity of a flag",
                               "x-ttywall": {"order": 13, "advanced": True}},
            "licensee": {"type": "string", "maxLength": 60, "title": "Name in the CHS notice",
                         "description": "chs: your name or organisation, as the licence notice asks",
                         "x-ttywall": {"order": 14, "advanced": True}},
            "url": {"type": "string", "format": "uri", "title": "Service URL",
                    "description": "Only for a mirror or a test server",
                    "x-ttywall": {"order": 15, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        provider = options.get("provider") or "noaa"
        if provider != "model" and not options.get("station"):
            return ["station"], "station-required"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._table: dict[str, Any] | None = None
        self._loaded = False
        self._fetched_here = False   # this instance asks once at start, whatever the saved table says
        self._error: Exception | None = None
        self._next_try = 0.0
        self._published = False
        self._observed: dict[str, Any] = {}
        self._observe_at = 0.0
        self._sun_cache: tuple[Any, list[dict[str, Any]]] = (None, [])

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, what: str, url: str, params: Mapping[str, str] | None = None) -> Any:
        with private_url(what):  # the query may be the place
            async with ctx.http().get(url, params=params or {},
                                      headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"{what} rejected the request (HTTP {r.status})")
                if r.status == 400 and b"API key" in await read_capped(r, MAX_BYTES):  # Open-Meteo's bad key
                    raise AuthError(f"{what} rejected the API key")
                if r.status != 200:
                    raise ConnectionError(f"{what} answered HTTP {r.status}")
                raw = await read_capped(r, MAX_BYTES, f"the {what} answer")
                try:
                    return json.loads(raw)
                except ValueError:
                    raise ValueError(f"{what} answered non-JSON") from None

    @staticmethod
    def _provider(ctx: Context) -> str:
        p = str(ctx.config.get("provider") or "noaa")
        if p not in PROVIDERS:
            raise ValueError("unknown provider")
        return p

    def _base(self, ctx: Context, provider: str) -> str:
        return str(ctx.config.get("url") or BASE[provider]).rstrip("/")

    def _key(self, ctx: Context) -> str:
        """What the saved table is for. Never anything derived from the location."""
        p = self._provider(ctx)
        return "|".join((p, "" if p == "model" else str(ctx.config.get("station") or ""),
                         str(ctx.config.get("datum") or "MLLW") if p == "noaa" else "",
                         str(ctx.config.get("timezone") or "auto")))

    def _zone(self, ctx: Context, found: str) -> str:
        cfg = str(ctx.config.get("timezone") or "auto")
        if cfg == "auto":
            return found
        if str(td.zone(cfg)) != cfg:
            raise ValueError("unknown timezone")
        return cfg

    async def _noaa_data(self, ctx: Context, **params: str) -> Any:
        body = await self._get(ctx, "NOAA", f"{self._base(ctx, 'noaa')}/api/prod/datagetter",
                               {"station": str(ctx.config.get("station")), "units": "metric", "time_zone": "gmt",
                                "format": "json", "application": "ttywall", **params})
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            raise ValueError(f"NOAA: {td.clean_name(body['error'].get('message'), 120)}")
        return body

    async def _noaa(self, ctx: Context, today_of: Callable[[str], date]) -> dict[str, Any]:
        station = quote(str(ctx.config.get("station") or ""), safe="")
        meta = await self._get(ctx, "NOAA", f"{self._base(ctx, 'noaa')}/mdapi/prod/webapi/stations/{station}.json")
        s = meta["stations"][0]
        lat, lon = td.number(s.get("lat"), 90), td.number(s.get("lng"), 180)
        tz = self._zone(ctx, td.noaa_zone(s.get("timezonecorr"), s.get("observedst"), s.get("state"), lat, lon))
        today = today_of(tz)
        span = {"product": "predictions", "datum": str(ctx.config.get("datum") or "MLLW"),
                "begin_date": f"{today - timedelta(days=1):%Y%m%d}",
                "end_date": f"{today + timedelta(days=TEN_DAYS + 1):%Y%m%d}"}
        hilo = await self._noaa_data(ctx, interval="hilo", **span)
        events = [[td.utc_stamp(r["t"]), str(r["type"])[:1].upper(), td.number(r["v"])]
                  for r in hilo["predictions"]]
        curve: list[tuple[float, float | None]] = []
        try:
            fine = await self._noaa_data(ctx, interval="6", **span)
            curve = [(td.utc_stamp(r["t"]), td.number(r["v"])) for r in fine["predictions"]]
        except ValueError:
            pass  # a subordinate station has highs and lows only: the curve is drawn between them
        return {"name": td.clean_name(s.get("name")), "tz": tz, "events": events, "curve": _regular(curve, 360),
                "pos": [lat, lon]}

    async def _chs_station(self, ctx: Context) -> dict[str, Any]:
        rows = await self._get(ctx, "CHS", f"{self._base(ctx, 'chs')}/api/v1/stations",
                               {"code": str(ctx.config.get("station") or "")})
        if not isinstance(rows, list) or not rows:
            raise ValueError("CHS knows no station with this code")
        sid = str(rows[0]["id"])
        if not (8 <= len(sid) <= 40 and sid.isalnum()):
            raise ValueError("unexpected station id from CHS")
        return {**rows[0], "id": sid}

    async def _chs_data(self, ctx: Context, sid: str, series: str, a: float, b: float,
                        **extra: str) -> list[tuple[float, float | None]]:
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        rows = await self._get(ctx, "CHS", f"{self._base(ctx, 'chs')}/api/v1/stations/{sid}/data",
                               {"time-series-code": series, "from": iso(a), "to": iso(b), **extra})
        if not isinstance(rows, list):
            raise ValueError("unexpected answer from CHS")
        return [(td.utc_stamp(r["eventDate"]), td.number(r["value"])) for r in rows]

    async def _chs(self, ctx: Context, today_of: Callable[[str], date]) -> dict[str, Any]:
        s = await self._chs_station(ctx)
        lat, lon = td.number(s.get("latitude"), 90), td.number(s.get("longitude"), 180)
        tz = self._zone(ctx, td.chs_zone(s.get("provinceCode"), s.get("chsRegionCode"), lat or 0.0, lon or 0.0))
        today = today_of(tz)
        start = td.midnight(today - timedelta(days=1), tz)
        end = td.midnight(today + timedelta(days=TEN_DAYS + 1), tz)
        hilo = await self._chs_data(ctx, s["id"], "wlp-hilo", start, end)
        events = td.classify(sorted((t, h) for t, h in hilo if h is not None))
        curve: list[tuple[float, float | None]] = []
        a = start
        while a < end:  # the curve series allows 7 days a request
            b = min(end, a + 7 * 86400)
            curve += await self._chs_data(ctx, s["id"], "wlp", a, b, resolution="FIFTEEN_MINUTES")
            a = b
        return {"name": td.clean_name(s.get("officialName")), "tz": tz, "events": events,
                "curve": _regular(curve, 900), "pos": [lat, lon]}

    def _place(self, ctx: Context) -> tuple[float, float]:
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("the location secret is not set (lat,lon in decimal degrees, or a grid square)")
        return parse_location(loc)

    async def _model(self, ctx: Context, today_of: Callable[[str], date]) -> dict[str, Any]:
        lat, lon = self._place(ctx)
        key = ctx.secret("api_key")
        host, extra = om.endpoint("marine", key)
        base = str(ctx.config.get("url") or host).rstrip("/")
        params = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "hourly": "sea_level_height_msl",
                  "past_days": "1", "forecast_days": str(TEN_DAYS), "timeformat": "unixtime",
                  "timezone": str(ctx.config.get("timezone") or "auto")}
        params.update(extra)
        body = await self._get(ctx, "Open-Meteo", f"{base}/v1/marine", params)
        tz = self._zone(ctx, td.clean_name(body.get("timezone"), 64) or "UTC")
        block = body["hourly"]
        curve = [(float(t), td.number(h)) for t, h in zip(block["time"], block["sea_level_height_msl"])]
        packed = _regular(curve, 3600)
        if not packed["heights"]:
            raise ValueError("Open-Meteo has no sea level for this place (inland?)")
        return {"name": "", "tz": tz, "curve": packed,
                "events": td.extrema(packed["t0"], packed["step"], packed["heights"]), "pos": None}

    async def _fetch(self, ctx: Context) -> dict[str, Any]:
        provider = self._provider(ctx)
        now = self._now()
        today_of = lambda tz: td.local_date(now, tz)  # noqa: E731
        fetch = {"noaa": self._noaa, "chs": self._chs, "model": self._model}[provider]
        try:
            raw = await fetch(ctx, today_of)
            events = sorted([int(round(t)), k, round(h, 3)] for t, k, h in raw["events"]
                            if k in ("H", "L") and h is not None)
        except AuthError:
            raise
        except (KeyError, TypeError, AttributeError, IndexError, OverflowError) as e:
            raise ValueError(f"unexpected answer from the tide service ({type(e).__name__})") from None
        if not events and not raw["curve"]["heights"]:
            raise ValueError("the tide service answered without predictions")
        pos = raw["pos"]
        return {"v": 1, "key": self._key(ctx), "fetched": int(now), "name": raw["name"], "tz": raw["tz"],
                "events": events, "curve": raw["curve"],
                "pos": pos if pos and None not in pos else None}

    async def _observe(self, ctx: Context) -> None:
        """Measured level and water temperature: optional, so a failure only drops them."""
        now, provider = self._now(), self._provider(ctx)
        if not ctx.config.get("observations") or provider == "model" or now < self._observe_at:
            return
        self._observe_at = now + OBSERVE_EVERY
        found: dict[str, Any] = {}
        try:
            if provider == "noaa":
                for product, key in (("water_level", "level"), ("water_temperature", "temp")):
                    try:
                        extra = {"datum": str(ctx.config.get("datum") or "MLLW")} if key == "level" else {}
                        row = (await self._noaa_data(ctx, product=product, date="latest", **extra))["data"][-1]
                        value = td.number(row["v"], 60)
                        if value is not None:
                            found[key] = (td.utc_stamp(row["t"]), value)
                    except (ValueError, KeyError, IndexError, TypeError):
                        continue
            else:
                s = await self._chs_station(ctx)
                rows = [r for r in await self._chs_data(ctx, s["id"], "wlo", now - 3600, now) if r[1] is not None]
                if rows:
                    found["level"] = rows[-1]
        except (AuthError, ConnectionError, aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError,
                AttributeError):
            pass
        self._observed = found

    # ---- publishing -------------------------------------------------------------------------------------------

    @staticmethod
    def _covers(table: Mapping[str, Any]) -> float:
        c = table["curve"]
        end = c["t0"] + (len(c["heights"]) - 1) * c["step"] if c["heights"] else 0
        return max(end, table["events"][-1][0] if table["events"] else 0)

    def _saved(self, ctx: Context) -> dict[str, Any] | None:
        t = ctx.load_state()
        try:
            if t["v"] != 1 or t["key"] != self._key(ctx):
                return None
            self._covers(t), t["fetched"] + 0, t["tz"] + "", t["name"] + "", t["pos"]
            return t
        except (KeyError, TypeError, IndexError):
            return None

    async def poll(self, ctx: Context) -> Snapshot:
        now = self._now()
        if self._provider(ctx) == "model":
            self._place(ctx)  # a missing or malformed place is reported at once, whatever table is saved
        if not self._loaded:
            self._table, self._loaded = self._saved(ctx), True
        table = self._table
        short = table is None or self._covers(table) < now + NEEDED
        due = not self._fetched_here or short or now - table["fetched"] >= REFETCH
        if due and (table is None or now >= self._next_try):
            try:
                table = await self._fetch(ctx)
            except Exception as e:  # noqa: BLE001  kept: the saved table may still do
                self._error, self._next_try = e, now + RETRY
            else:
                self._table, self._fetched_here, self._error = table, True, None
                self._next_try = now + RETRY     # also after success: an answer that ends soon is not hammered
                ctx.save_state(table)
        if table is None:
            raise self._error or ConnectionError("no predictions yet")
        await self._observe(ctx)
        snap = self._snapshot(ctx, table, now)
        if self._error is not None and self._covers(table) < now + NEEDED:
            if not self._published:  # after a restart the widgets still get what there is
                self._published = True
                ctx.publish(snap)
            raise self._error
        self._published = True
        return snap

    def _sun_days(self, ctx: Context, table: Mapping[str, Any], now: float) -> list[dict[str, Any]]:
        """Sun and moon of yesterday to eight days ahead, to the minute. For a model the place is rounded to a tenth
        of a degree first."""
        tz = table["tz"]
        if table["pos"]:
            lat, lon = table["pos"]
        else:
            try:
                lat, lon = (round(v, 1) for v in self._place(ctx))
            except ValueError:
                return []
        today = td.local_date(now, tz)
        key = (lat, lon, tz, today)
        if self._sun_cache[0] != key:
            out = []
            for n in range(-1, 9):              # the page draws a week (#786)
                day = today + timedelta(days=n)
                s = astro.sun_times(lat, lon, day, str(td.zone(tz)))
                rise, sset = astro.moon_times(lat, lon, td.midnight(day, tz))
                # what the sun does at noon, so that a polar day and a polar night can be told apart
                high = astro.sun_altitude(lat, lon, astro.sun_point(s.noon))
                out.append({"date": day.isoformat(), "first_light": _minute(s[0]), "sunrise": _minute(s[1]),
                            "sunset": _minute(s[3]), "last_light": _minute(s[4]), "moonrise": _minute(rise),
                            "moonset": _minute(sset),
                            "sky": "day" if high >= astro.SUNRISE_ALT else "twilight" if high >= astro.CIVIL_ALT
                                   else "night"})
            self._sun_cache = (key, out)
        return self._sun_cache[1]

    def _snapshot(self, ctx: Context, table: Mapping[str, Any], now: float) -> Snapshot:
        cfg = ctx.config
        provider = self._provider(ctx)
        imperial = cfg.get("units") == "imperial"
        scale = td.FEET if imperial else 1.0
        conv = lambda h: None if h is None else round(h * scale, 2)  # noqa: E731
        tz = table["tz"]
        events = [[t, k, conv(h)] for t, k, h in table["events"]]
        curve = {"t0": table["curve"]["t0"], "step": table["curve"]["step"],
                 "heights": [conv(h) for h in table["curve"]["heights"]]}
        today = td.local_date(now, tz)
        noon = td.midnight(today, tz) + 43200
        springs = td.springs_or_neaps(today, tz, curve, events, astro.spring_neap(noon).state)
        rng = td.day_range(today, tz, curve, events)
        name = str(cfg.get("name") or "").strip() or table["name"] or "Tides"
        lit, waxing, phase = astro.moon_phase(now)
        credit, licence, required = CREDITS[provider]
        height = td.height_at(now, curve, events)
        facts: dict[str, Any] = {
            "station_name": name, "provider": provider, "unit": "ft" if imperial else "m",
            "datum": {"noaa": str(cfg.get("datum") or "MLLW"), "chs": "CD", "model": "MSL"}[provider],
            "estimate": provider == "model", "tz": tz,
            "hour_format": "12h" if cfg.get("hour_format") == "12h" else "24h", "days": int(cfg.get("days") or 7),
            "events": [{"t": t, "type": k, "height": h} for t, k, h in events], "curve": curve,
            "now_height": None if height is None else round(height, 2), "state": td.tide_state(events, now),
            "range_today": None if rng is None else round(rng, 2), "springs_neaps": springs,
            "fetched": table["fetched"], "covers_until": int(self._covers(table)),
            "moon_phase": phase, "moon_lit": round(lit * 100), "moon_waxing": waxing,
            "sun": self._sun_days(ctx, table, now),
            "credit": credit, "licence": licence, "credit_required": required,
        }
        for key, kind in (("next_high", "H"), ("next_low", "L")):
            e = td.following(events, now, kind)
            if e:
                facts[key] = {"t": e[0], "height": e[2]}
        for row in facts["sun"]:
            if row["date"] == today.isoformat():
                facts.update({k: v for k, v in row.items() if k not in ("date", "sky") and v is not None})
        if provider == "chs":
            facts["notice"] = CHS_NOTICE.format(user=str(cfg.get("licensee") or "").strip() or "of this display")
        level, temp = self._observed.get("level"), self._observed.get("temp")
        if level and now - level[0] <= OBSERVED_MAX_AGE:
            facts.update(observed_height=conv(level[1]), observed_at=int(level[0]))
        if temp and now - temp[0] <= OBSERVED_MAX_AGE:
            facts.update(water_temp=round(temp[1] * 9 / 5 + 32 if imperial else temp[1], 1),
                         temp_unit="F" if imperial else "C")
        return Snapshot(items=tuple(self._flags(cfg, facts, events, now)), facts=facts)

    @staticmethod
    def _flags(cfg: Mapping[str, Any], facts: Mapping[str, Any], events: list, now: float) -> list[Item]:
        out: list[Item] = []
        sev = Severity.parse(str(cfg.get("alert_severity") or "info"))
        ahead = now + int(cfg.get("alert_hours") or 12) * 3600
        for option, kind, key, word in (("high_above", "H", "high_water", "High water"),
                                        ("low_below", "L", "low_water", "Low water")):
            limit = cfg.get(option)
            if limit is None:
                continue
            hit = [e for e in events if e[1] == kind and now <= e[0] <= ahead
                   and (e[2] > limit if kind == "H" else e[2] < limit)]
            if not hit:
                continue
            t, _, h = hit[0]
            when = datetime.fromtimestamp(t, td.zone(facts["tz"]))
            text = f"{td.height_text(h)} {facts['unit']} at {when:%a} {clock(when, facts['hour_format'])}"
            if facts["estimate"]:
                text += " (model estimate)"
            out.append(Item(key, f"{word} {facts['station_name']}", sev, text, labels={"kind": key}))
        return out

    async def test(self, ctx: Context) -> str:
        table = await self._fetch(ctx)
        f = self._snapshot(ctx, table, self._now()).facts
        word = " (model estimate)" if f["estimate"] else ""
        return f"connected; {f['station_name']}: {len(f['events'])} highs and lows{word}"


def _regular(rows: list[tuple[float, float | None]], step: int) -> dict[str, Any]:
    """Samples on an even grid of ``step`` seconds (a gap stays None)."""
    known = {int(round(t / step)): h for t, h in rows}
    if not known or all(h is None for h in known.values()):
        return {"t0": 0, "step": step, "heights": []}
    first, last = min(known), max(known)
    if last - first > 20_000:
        raise ValueError("unexpected times from the tide service")
    return {"t0": first * step, "step": step,
            "heights": [None if known.get(i) is None else round(known[i], 3) for i in range(first, last + 1)]}


# ---- widgets ---------------------------------------------------------------------------------------------------

ESTIMATE = "model estimate"
NOT_NAV = "Not for navigation"
_HOURS = {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Hours"}


def clock(when: datetime, fmt: str, short: bool = False) -> str:
    if fmt != "12h":
        return f"{when:%H:%M}"
    half = "PM" if when.hour >= 12 else "AM"
    text = f"{when.hour % 12 or 12}:{when:%M}"
    return text + (half[0].lower() if short else f" {half}")


def _span(seconds: float) -> str:
    m = max(0, int(seconds)) // 60
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d}"


def _schema(**more: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "properties": {"hour_format": _HOURS, **more}}


class _Widget:
    """The header (title, "model estimate"), the footer and the clock the tide widgets share."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.hour_format = str(o.get("hour_format", "inherit"))

    def time(self, view: SourceView, t: float | None, short: bool = False) -> str:
        if t is None:
            return "-"
        fmt = self.hour_format if self.hour_format != "inherit" else str(view.facts.get("hour_format", "24h"))
        return clock(datetime.fromtimestamp(t, td.zone(str(view.facts.get("tz")))), fmt, short)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "events" not in view.facts:
            notice(canvas, view, "no predictions")
            return
        self.draw(view, canvas)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        raise NotImplementedError

    @staticmethod
    def header(view: SourceView, canvas: Canvas, title: str) -> None:
        right = ESTIMATE if view.facts.get("estimate") else ""
        room = canvas.w - (len(right) + 1 if right else 0)
        canvas.text_ellipsis(0, 0, title, room, C_WHITE, bold=True)
        if right:
            canvas.text_ellipsis(max(0, canvas.w - len(right)), 0, right, canvas.w, C_YELLOW)

    @staticmethod
    def age(view: SourceView) -> str:
        old = view.now - view.facts.get("fetched", view.now)
        return f"predictions fetched {fmt_age(old)} ago" if old >= AGE_SHOWN else ""

    def footer_row(self, view: SourceView, canvas: Canvas) -> int:
        """The footer's row. With a required credit the last row is left to it."""
        return canvas.h - (2 if view.facts.get("credit_required") else 1)

    def footer(self, view: SourceView, canvas: Canvas, used: int, nav: bool = True) -> None:
        """How old the predictions are, else "Not for navigation", when a row below ``used`` is free."""
        y = self.footer_row(view, canvas)
        text = self.age(view) or (NOT_NAV if nav else "")
        if text and y >= used:
            canvas.text_ellipsis(0, y, text, canvas.w, C_YELLOW if self.age(view) else C_DIM)


class NextWidget(_Widget):
    """Rising or falling, the next high or low in big digits with time and countdown, then the one after."""

    options_schema = _schema()
    size_hints = SizeHints((40, 8), (44, 10), (100, 20), "both")

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        events = [e for e in f["events"] if e["t"] >= view.now][:2]
        state = td.tide_state([[e["t"], e["type"], e["height"]] for e in f["events"]], view.now)
        self.header(view, canvas, f"{state.upper() or 'TIDE'}  {f['station_name']}".strip())
        if not events:
            canvas.text_ellipsis(0, 1, "no more predictions", canvas.w, C_GREY)
            self.footer(view, canvas, 2)
            return
        unit = f["unit"]
        e = events[0]
        word = "High" if e["type"] == "H" else "Low"
        lines = [f"{word} {td.height_text(e['height'])} {unit}", f"at {self.time(view, e['t'])}", f"in {_span(e['t'] - view.now)}"]
        y = 1
        drawn = None
        if canvas.h >= 7:
            drawn = draw_big(canvas, 0, 1, f"{td.height_text(e['height'])}", C_CYAN, canvas.w - 20, min(canvas.h - 4, 9), max_scale=5)
        if drawn:
            x = drawn[0] + 2
            for i, text in enumerate(lines):
                canvas.text_ellipsis(x, 1 + i, text, canvas.w - x, C_WHITE if i == 0 else C_GREY, bold=i == 0)
            y = 1 + max(drawn[1], 3)
        else:
            canvas.text_ellipsis(0, 1, f"{lines[0]} {lines[1]}", canvas.w, C_WHITE, bold=True)
            canvas.text_ellipsis(0, 2, lines[2], canvas.w, C_GREY)
            y = 3
        if len(events) > 1 and y < canvas.h:
            n = events[1]
            canvas.text_ellipsis(0, y, f"then {'High' if n['type'] == 'H' else 'Low'} {td.height_text(n['height'])} {unit} at "
                                       f"{self.time(view, n['t'])}", canvas.w, C_GREY)
            y += 1
        extra = []
        if f.get("observed_height") is not None:
            extra.append(f"observed {td.height_text(f['observed_height'])} {unit} (preliminary)")
        if f.get("water_temp") is not None:
            extra.append(f"water {f['water_temp']:.1f} {f['temp_unit']}")
        limit = self.footer_row(view, canvas)
        for text in extra + [f"heights above {f['datum']}"]:
            if y >= limit:
                break
            canvas.text_ellipsis(0, y, text, canvas.w, C_DIM)
            y += 1
        self.footer(view, canvas, y)


class TableWidget(_Widget):
    """Highs and lows per day, today marked, springs and neaps noted. Option ``days``."""

    options_schema = _schema(days={"type": "integer", "minimum": 1, "maximum": 8, "title": "Days listed"})
    size_hints = SizeHints((40, 8), (50, 12), (100, 24), "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.days = int((options or {}).get("days") or 0)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        tz = str(f["tz"])
        events = [[e["t"], e["type"], e["height"]] for e in f["events"]]
        note = f.get("springs_neaps")
        note = f", {note}" if note in ("springs", "neaps") else ""
        self.header(view, canvas, f"{f['station_name']} ({f['unit']}, {f['datum']}){note}")
        today = td.local_date(view.now, tz)
        shown = range(self.days or int(f.get("days", 7)))
        cells = {n: [(kind, f"{kind}{self.time(view, t, short=True):>6} {td.height_text(h)}")
                     for t, kind, h in td.day_events(events, today + timedelta(days=n), tz)] for n in shown}
        label = 7
        cell = 1 + max((len(text) for row in cells.values() for _, text in row), default=11)  # -2.2 is wider than 2.2
        per_row = max(1, (canvas.w - label + 1) // cell)
        limit = self.footer_row(view, canvas)
        y = 1
        for n, found in cells.items():
            day = today + timedelta(days=n)
            need = max(1, -(-len(found) // per_row))
            if not found:
                continue
            if y + need > canvas.h - (1 if f.get("credit_required") else 0):
                break
            canvas.text_ellipsis(0, y, "Today" if not n else f"{day:%a} {day.day}", label - 1,
                                 C_WHITE if not n else C_GREY, bold=not n)
            for i, (kind, text) in enumerate(found):
                canvas.text_ellipsis(label + (i % per_row) * cell, y + i // per_row, text, cell - 1,
                                     C_CYAN if kind == "H" else C_GREY)
            y += need
        y = self._notice(view, canvas, y, limit)
        self.footer(view, canvas, y)

    @staticmethod
    def _notice(view: SourceView, canvas: Canvas, y: int, limit: int) -> int:
        """The licence notice in full (CHS), when the free rows hold all of it."""
        text = str(view.facts.get("notice") or "")
        if not text or canvas.w < 20:
            return y
        lines = [""]
        for word in text.split():
            if lines[-1] and len(lines[-1]) + 1 + len(word) > canvas.w:
                lines.append("")
            lines[-1] = f"{lines[-1]} {word}".strip()
        if y + 1 + len(lines) > limit:
            return y
        for i, line in enumerate(lines):
            canvas.text_ellipsis(0, y + 1 + i, line, canvas.w, C_DIM)
        return y + 1 + len(lines)


class CurveWidget(_Widget):
    """The tide curve for 24 or 48 hours with a "now" column, highs and lows labelled, night hours dim."""

    options_schema = _schema(hours={"enum": [24, 48], "default": 24, "title": "Hours shown"})
    size_hints = SizeHints((40, 8), (72, 14), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.hours = 48 if (options or {}).get("hours") == 48 else 24

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        events = [[e["t"], e["type"], e["height"]] for e in f["events"]]
        self.header(view, canvas, f"{f['station_name']}  next {self.hours} h")
        axis = 5
        width = canvas.w - axis
        foot = self.footer_row(view, canvas)
        top, bottom = 2, max(2, foot - 1)     # plot rows are top..bottom-1; times go on ``bottom``
        if bottom - top < 1 or width < 8:
            return
        step = self.hours * 3600 / width
        start = view.now - step * (width // 8)
        columns = [start + (i + 0.5) * step for i in range(width)]
        now_col = min(width - 1, max(0, int((view.now - start) / step)))
        values = [td.height_at(t, f["curve"], events) for t in columns]
        known = [v for v in values if v is not None]
        if not known:
            canvas.text_ellipsis(0, 1, "no predictions for these hours", canvas.w, C_GREY)
            return
        lo, hi = min(known), max(known)
        span = (hi - lo) or 1.0
        rows = bottom - top
        levels = canvas.glyphs.spark
        canvas.text(0, top, td.height_text(hi).rjust(axis - 1), C_DIM)
        if rows > 1:
            canvas.text(0, bottom - 1, td.height_text(lo).rjust(axis - 1), C_DIM)
        days = [(d["sunrise"], d["sunset"]) for d in f.get("sun", []) if d.get("sunrise") and d.get("sunset")]
        for i, (t, v) in enumerate(zip(columns, values)):
            x = axis + i
            if i == now_col:
                for y in range(top, bottom):
                    canvas.text(x, y, "|", C_YELLOW)
            if v is None:
                continue
            fg = C_YELLOW if i == now_col else C_CYAN if not days or any(a <= t <= b for a, b in days) else C_DIM
            # the lowest water keeps a sliver so the curve never breaks
            fill = max(1, round(((v - lo) / span) * (rows * len(levels) - 1)) + 1)
            for r in range(rows):
                part = min(len(levels), fill - r * len(levels))
                if part <= 0:
                    break
                canvas.text(x, bottom - 1 - r, canvas.glyphs.shades[-1] if part == len(levels) else levels[part - 1], fg)
        used_top = used_bottom = axis
        for t, kind, h in events:
            i = int((t - start) / step)
            if not 0 <= i < width:
                continue
            for y, text, used in ((1, f"{kind} {td.height_text(h)}", "top"), (bottom, self.time(view, t, short=True), "bottom")):
                x = min(canvas.w - len(text), max(axis, axis + i - len(text) // 2))
                if x < (used_top if used == "top" else used_bottom):
                    continue
                canvas.text(x, y, text, C_WHITE if y == 1 else C_GREY)
                if used == "top":
                    used_top = x + len(text) + 1
                else:
                    used_bottom = x + len(text) + 1
        self.footer(view, canvas, bottom + 1, nav=False)


class SunMoonWidget(_Widget):
    """First light, sunrise, sunset, last light; the moon's phase, how much of it is lit, its rise and set."""

    options_schema = _schema()
    size_hints = SizeHints((40, 8), (44, 8), (80, 12), "both")

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        self.header(view, canvas, f"Sun and moon  {f['station_name']}")
        today = td.local_date(view.now, str(f["tz"])).isoformat()
        day = next((d for d in f.get("sun", []) if d["date"] == today), None)
        if day is None:
            canvas.text_ellipsis(0, 1, "no sun times", canvas.w, C_GREY)
        else:
            half = canvas.w // 2
            for y, pair in enumerate((("First light", "first_light", "Sunrise", "sunrise"),
                                      ("Sunset", "sunset", "Last light", "last_light")), 1):
                for x, label, key in ((0, pair[0], pair[1]), (half, pair[2], pair[3])):
                    canvas.text_ellipsis(x, y, label, half - 1, C_DIM)
                    canvas.text_ellipsis(x + 12, y, self.time(view, day.get(key)), half - 12, C_WHITE)
        canvas.text_ellipsis(0, 3, f"{f['moon_phase']}, {f['moon_lit']}% lit", canvas.w, C_CYAN)
        if day is not None:
            canvas.text_ellipsis(0, 4, f"Moonrise {self.time(view, day.get('moonrise'))}   "
                                       f"Moonset {self.time(view, day.get('moonset'))}", canvas.w, C_GREY)
        self.footer(view, canvas, 5, nav=False)


class TideProblemsWidget(ProblemsWidget):
    """The source's flags; a model source says so here too."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if view.facts.get("estimate") and canvas.h > 1:
            canvas.text_ellipsis(0, 0, ESTIMATE, canvas.w, C_YELLOW)
            canvas = canvas.sub(0, 1, canvas.w, canvas.h - 1)
        super().render(view, canvas, caps)


class BoardWidget(BoardPicture, NextWidget):
    """``next`` as text; on graphics displays the picture of the full-screen page's tide part (#786): tide now and
    next, the moon and 27 hours of the curve. Options: ``hour_format``, ``units``, ``pixels``."""

    options_schema = _schema(units={"enum": ["inherit", "metric", "imperial"], "default": "inherit", "title": "Units"},
                             pixels={"enum": ["auto", "off"], "default": "auto",
                                     "title": "Picture on graphics displays"})
    pixel_min = (48, 14)

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.init_pixels(options or {})


TidesPlugin.widgets = {"board": BoardWidget, "next": NextWidget, "curve": CurveWidget, "table": TableWidget, "sun_moon": SunMoonWidget,
                       "problems": TideProblemsWidget}
