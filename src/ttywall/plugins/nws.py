"""nws plugin: the forecast of the US National Weather Service (api.weather.gov), filling the weather data contract
(docs/weather-contract.md, #587). United States and its territories only.

Read-only ``GET``s: ``/points/<lat>,<lon>`` (which forecast grid the place is in; asked again after some hours), then
that grid's ``forecast`` (12 hour periods) and ``forecast/hourly``. NWS asks for an identifying User-Agent (no personal
data here). The place is the write-only secret ``location``; neither it nor the grid it falls in (which gives the place
away to a few kilometres) is put in facts, items, logs or error texts."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import ttywall.plugins._weather as wx
import ttywall.plugins._weather_pro as wpro
from ttywall.plugin_api import Context, Item, Plugin, Severity, Snapshot
from ttywall.plugins._adsb import remember_home
from ttywall.plugins._common import ProblemsWidget, parse_location, private_url
from ttywall.plugins._station import MS_TO, number
import ttywall.plugins.weather as ow

DEFAULT_URL = "https://api.weather.gov"
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
MIN_INTERVAL = 300.0
POINT_TTL = 6 * 3600.0   # NWS: the grid of a place can change, ask again now and then
MAX_BYTES = 2 * 1024 * 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069]+")
_GRID_PATH = re.compile(r"^/gridpoints/[A-Z]{3}/\d{1,4},\d{1,4}/forecast(/hourly)?$")
_WIND = {"km/h": 1 / 3.6, "mph": 0.44704, "kt": 0.514444, "kts": 0.514444, "m/s": 1.0}
_UNIT_CODES = {"km_h-1": "km/h", "m_s-1": "m/s", "mi_h-1": "mph", "kt": "kt"}


def wmo_of_text(text: Any) -> int | None:
    """The WMO weather code of an NWS ``shortForecast`` (its first part, before "then"); None when it says nothing
    the codes have (never guessed)."""
    if not isinstance(text, str):
        return None
    t = text.lower().split(" then ")[0]
    heavy, light = "heavy" in t, "light" in t or "slight chance" in t
    if "thunder" in t or "t-storm" in t:
        return 95
    if "freezing drizzle" in t:
        return 56
    if "freezing fog" in t:
        return 48
    if "freezing" in t or "sleet" in t or "ice pellet" in t or "wintry" in t or ("rain" in t and "snow" in t):
        return 66
    if "snow" in t or "flurr" in t or "blizzard" in t:
        if "shower" in t:
            return 85
        return 75 if heavy or "blizzard" in t else 71 if light or "flurr" in t else 73
    if "hail" in t:
        return 96
    if "drizzle" in t:
        return 53
    if "shower" in t:
        return 80 if light else 82 if heavy else 81
    if "rain" in t:
        return 65 if heavy else 61 if light else 63
    if "fog" in t:
        return 45
    if "mostly cloudy" in t or "considerable cloud" in t:
        return 3
    if "partly" in t:
        return 2
    if "mostly sunny" in t or "mostly clear" in t:
        return 1
    if "cloudy" in t or "overcast" in t:
        return 3
    if "sunny" in t or re.search(r"\bclear\b", t):   # not "gradual clearing"
        return 0
    return None


def _celsius(v: Any, unit: Any = None) -> float | None:
    """A temperature as C: a number with ``temperatureUnit``, or a ``{unitCode, value}`` object."""
    if isinstance(v, Mapping):
        unit, v = str(v.get("unitCode", "")).rsplit(":", 1)[-1], v.get("value")
    n = number(v)
    u = str(unit or "").lower()
    if n is None or u not in ("c", "f", "degc", "degf"):
        return None
    return (n - 32) * 5 / 9 if u.endswith("f") else n


def _speed(v: Any) -> float | None:
    """A wind speed as m/s from ``"15 km/h"``, ``"5 to 10 mph"`` (the middle of the range) or a ``{unitCode, value}``
    object (or its ``minValue``/``maxValue``)."""
    if isinstance(v, Mapping):
        unit = _UNIT_CODES.get(str(v.get("unitCode", "")).rsplit(":", 1)[-1])
        nums = [n for n in (number(v.get("value")),) if n is not None] or \
               [n for n in (number(v.get("minValue")), number(v.get("maxValue"))) if n is not None]
    elif isinstance(v, str):
        parts = v.strip().rsplit(" ", 1)
        unit = parts[-1].lower()
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", parts[0])][:2] if len(parts) == 2 else []
    else:
        return None
    k = _WIND.get(unit or "")
    return None if k is None or not nums else sum(nums) / len(nums) * k


def _percent(v: Any) -> int | None:
    n = number(v.get("value")) if isinstance(v, Mapping) else None
    return None if n is None or not 0 <= n <= 100 else int(round(n))


def _periods(body: Any) -> list[tuple[datetime, Mapping[str, Any]]]:
    out = []
    for p in body["properties"]["periods"][:200]:
        ts = datetime.fromisoformat(str(p["startTime"]))
        if ts.tzinfo is None:
            raise ValueError("time without a zone")
        out.append((ts, p))
    if not out:
        raise ValueError("no periods")
    return out


class NwsPlugin(Plugin):
    api = 1
    name = "nws"
    title = "Weather (US National Weather Service)"
    category = "weather"
    page_scenes = ("weather", "daypicture")
    summary = "Hourly and daily forecast of the US National Weather Service (api.weather.gov), US only, no key."
    keywords = ("forecast", "temperature", "wind", "nws", "noaa", "weather.gov", "usa")
    provides = ("weather",)
    weather_fields = frozenset({
        "temperature", "dew_point", "humidity", "wind", "wind_dir", "condition", "condition_code", "observed_ts",
        "temp_high", "temp_low", "hourly", "daily"})
    default_interval = 1800.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "maxLength": 40, "title": "Place name",
                     "description": "Shown on the current widget. Empty: Weather (never the coordinates)",
                     "x-ttywall": {"order": 3}},
            "units": {"enum": ["metric", "imperial"], "default": "imperial", "title": "Units",
                      "description": "metric: C, km/h. imperial: F, mph", "x-ttywall": {"order": 4}},
            "wind_unit": {"enum": ["kmh", "ms", "mph", "kn"], "title": "Wind speed unit",
                          "description": "Empty: km/h (metric) or mph (imperial)", "x-ttywall": {"order": 5}},
            "days": {"type": "integer", "minimum": 1, "maximum": 7, "default": 7, "title": "Forecast days",
                     "x-ttywall": {"order": 7}},
            "hours": {"type": "integer", "minimum": 1, "maximum": 48, "default": 24, "title": "Forecast hours",
                      "x-ttywall": {"order": 8}},
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "NWS URL",
                    "description": "Only for a proxy or mirror", "x-ttywall": {"order": 9, "advanced": True}},
        },
    }
    secrets = {"location": "The place as 'lat,lon' in decimal degrees, e.g. 38.8894,-77.0352, or a grid square "
                           "(locator, 6 or more characters are better for local weather) (required; write-only, sent "
                           "only to the US National Weather Service, rounded to four decimals)"}

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._point: tuple[tuple[str, str], float, tuple[str, str]] | None = None   # key, when, the two paths

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "the forecast changes about hourly: use 5m or more"
        return None

    async def _get(self, ctx: Context, url: str, params: Mapping[str, str] | None = None) -> tuple[int, Any]:
        with private_url("NWS"):
            async with ctx.http().get(url, params=params, headers={"User-Agent": USER_AGENT,
                                                                   "Accept": "application/geo+json"}) as r:
                if r.status != 200:
                    return r.status, None
                raw = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    raw += chunk
                    if len(raw) > MAX_BYTES:
                        raise ValueError("NWS answered too much")
        try:
            return 200, json.loads(bytes(raw))
        except (ValueError, RecursionError):
            raise ValueError("NWS answered non-JSON") from None

    async def _paths(self, ctx: Context, base: str, lat: float, lon: float) -> tuple[str, str]:
        # four decimals at most and no trailing zeros: NWS redirects anything else
        place = ",".join(f"{v:.4f}".rstrip("0").rstrip(".") for v in (lat, lon))
        key = (base, place)
        if self._point and self._point[0] == key and 0 <= self._now() - self._point[1] < POINT_TTL:
            return self._point[2]
        status, body = await self._get(ctx, f"{base}/points/{place}")
        if status == 404:
            raise ValueError("NWS has no forecast for this place (United States and its territories only)")
        if status != 200:
            raise ConnectionError(f"NWS answered HTTP {status}")
        try:
            # only the path is taken from the answer: the request always goes to the configured server
            paths = tuple(urlsplit(str(body["properties"][k])).path for k in ("forecast", "forecastHourly"))
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from NWS (no forecast address)") from None
        if not all(_GRID_PATH.match(p) for p in paths):
            raise ValueError("unexpected answer from NWS (no forecast address)")
        self._point = (key, self._now(), (paths[0], paths[1]))
        return paths[0], paths[1]

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("the location secret is not set (lat,lon in decimal degrees, or a grid square)")
        lat, lon = parse_location(loc)
        remember_home(ctx.id, (lat, lon))   # process memory only: the sky of the day picture (#827)
        base = str(cfg.get("url") or DEFAULT_URL).rstrip("/")
        units = cfg.get("units") or "imperial"
        bodies = []
        for path in await self._paths(ctx, base, lat, lon):
            status, body = await self._get(ctx, f"{base}{path}", {"units": "us" if units == "imperial" else "si"})
            if status != 200:
                if status == 404:
                    self._point = None   # the grid moved: ask /points again next time
                raise ConnectionError(f"NWS answered HTTP {status}")
            bodies.append(body)
        try:
            facts = self._facts(bodies[0], bodies[1], cfg)
        except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError) as e:
            raise ValueError(f"unexpected answer from NWS ({type(e).__name__})") from None
        facts["strip"] = f"{ow._fmt(facts['temperature'])}{facts['temp_unit']} {facts['condition']}".strip()
        return Snapshot(items=(Item("current", str(facts["place"]), Severity.OK, facts["strip"],
                                    labels={"kind": "weather"}),), facts=facts)

    def _facts(self, twelve: Any, hourly_body: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
        units = cfg.get("units") or "imperial"
        wind = cfg.get("wind_unit") or ow.DEFAULT_WIND[units]
        hours, days = int(cfg.get("hours") or 24), int(cfg.get("days") or 7)
        imp = units == "imperial"

        def temp(c: float | None) -> float | None:
            return None if c is None else round(c * 9 / 5 + 32 if imp else c, 1)

        def speed(ms: float | None) -> float | None:
            return None if ms is None else round(ms * MS_TO[wind], 1)

        series = _periods(hourly_body)
        halves = _periods(twelve)
        now = datetime.fromtimestamp(self._now(), series[0][0].tzinfo)
        cur_i = max([i for i, (ts, _) in enumerate(series) if ts <= now] or [0])
        ts0, cur = series[cur_i]
        if (now - ts0).total_seconds() > 3 * 3600:
            raise ValueError("the hourly forecast is out of date")   # never publish old data as fresh

        hourly = []
        for ts, p in series[cur_i:cur_i + hours]:
            row = {"time": ts.isoformat(), "temp": temp(_celsius(p.get("temperature"), p.get("temperatureUnit"))),
                   "pop": _percent(p.get("probabilityOfPrecipitation")), "code": wmo_of_text(p.get("shortForecast"))}
            if isinstance(p.get("isDaytime"), bool):
                row["is_day"] = p["isDaytime"]
            for name, key in (("wind", "windSpeed"), ("gust", "windGust")):
                v = speed(_speed(p.get(key)))
                if v is not None:
                    row[name] = v
            hourly.append(row)

        per_day: dict[Any, dict[str, Any]] = {}
        for ts, p in halves:
            d = per_day.setdefault(ts.date(), {"high": None, "low": None, "early": None, "pop": None, "code": None})
            t = temp(_celsius(p.get("temperature"), p.get("temperatureUnit")))
            pop = _percent(p.get("probabilityOfPrecipitation"))
            code = wmo_of_text(p.get("shortForecast"))
            if pop is not None:
                d["pop"] = max(d["pop"] or 0, pop)
            if p.get("isDaytime"):
                d["high"], d["code"] = t, code
                continue
            d["code"] = code if d["code"] is None else d["code"]
            # "Overnight" (the small hours of the day) only stands in when the day has no evening period
            d["early" if ts.hour < 12 else "low"] = t
        today = now.date()
        daily = [{"date": day.isoformat(), "high": v["high"], "low": v["low"] if v["low"] is not None else v["early"],
                  "rain": None, "pop": v["pop"], "code": v["code"]}
                 for day, v in sorted(per_day.items()) if day >= today][:days]
        t0 = daily[0] if daily and daily[0]["date"] == today.isoformat() else {}

        code = wmo_of_text(cur.get("shortForecast"))
        text = " ".join(_CONTROL.sub(" ", str(cur.get("shortForecast") or "")).split())[:60]
        t = temp(_celsius(cur.get("temperature"), cur.get("temperatureUnit")))
        if t is None:
            raise ValueError("temperature missing")
        deg = cur.get("windDirection")
        name = str(cfg.get("name") or "").strip()
        facts: dict[str, Any] = {
            "place": name or "Weather", "temperature": t, "dew_point": temp(_celsius(cur.get("dewpoint"))),
            "humidity": _percent(cur.get("relativeHumidity")), "wind": speed(_speed(cur.get("windSpeed"))),
            "wind_dir": ow.COMPASS.index(deg) * 22.5 if deg in ow.COMPASS else None,
            "weather_code": code, "condition": text or ow.describe(code)[0], "condition_code": wx.condition_from_wmo(code),
            "temp_high": t0.get("high"), "temp_low": t0.get("low"), "rain_chance": t0.get("pop"),
            "temp_unit": ow.TEMP_UNITS[units], "wind_unit": ow.WIND_UNITS[wind], "rain_unit": ow.RAIN_UNITS[units],
            "observed_ts": int(ts0.timestamp()), "observed": ts0.isoformat(timespec="minutes"),
            "hourly": hourly, "daily": daily,
            "is_day": cur["isDaytime"] if isinstance(cur.get("isDaytime"), bool) else None,
        }
        return wx.alias(facts)

    async def test(self, ctx: Context) -> str:
        f = (await self.poll(ctx)).facts
        return f"connected; {f['place']}: {f['strip']}"


NwsPlugin.widgets = {"current": ow.CurrentWidget, "hourly": ow.HourlyWidget, "daily": ow.DailyWidget,
                     "problems": ProblemsWidget, **wpro.widgets_for(NwsPlugin.weather_fields)}
