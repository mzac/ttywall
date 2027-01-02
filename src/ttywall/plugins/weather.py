"""weather plugin: current conditions, forecast and official alerts (docs/plugins/weather.md).

Read-only: one ``GET <url>/v1/forecast`` of Open-Meteo (no key needed; a commercial customer key is the optional secret
``api_key``) per poll, and with ``alerts: nws`` one
``GET <nws_url>/alerts/active?point=<lat>,<lon>`` of the US National Weather Service (public, a User-Agent without
personal data is required). ``alerts: canada`` and ``alerts: meteoalarm`` read Environment Canada and MeteoAlarm
instead (``_weather_alerts.py``); those two are never told the place. Nothing else is ever requested.

The place is private: it is the write-only secret ``location`` (``lat,lon`` or a grid square), sent only to Open-Meteo
and NWS and never put in facts, items, logs or error texts (the fallback place name is "Weather", not the coordinates).
"""

from __future__ import annotations

import asyncio
import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping

import aiohttp

import ttywall.plugins._openmeteo as om
import ttywall.plugins._weather as wx
import ttywall.plugins._weather_alerts as wa
import ttywall.plugins._weather_pro as wpro
from ttywall.render import boxunits
from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._adsb import remember_home
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREY, C_RED, C_WHITE, C_YELLOW, V_SPARK,
                                     ProblemsWidget, draw_big, notice, parse_location, private_url, spark, draw_range_bars, temp_colour)

DEFAULT_URL = "https://api.open-meteo.com"
DEFAULT_NWS_URL = wa.DEFAULT_NWS_URL
DEFAULT_AIR_URL = "https://air-quality-api.open-meteo.com"
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"  # NWS asks for an identifying agent; no personal data
SEV_CHOICES = wa.SEV_CHOICES
ALERT_DEFAULTS = wa.ALERT_DEFAULTS
MAX_ALERTS = wa.MAX_ALERTS
# forecast thresholds (all opt-in): key -> (title, contract hourly field, unit fact, side, warn option, crit option)
THRESHOLDS = (
    ("heat", "Heat forecast", "temp", "temp_unit", "max", "warn_temp_above", "crit_temp_above"),
    ("cold", "Cold forecast", "temp", "temp_unit", "min", "warn_temp_below", "crit_temp_below"),
    ("wind", "Wind forecast", "wind", "wind_unit", "max", "warn_wind", "crit_wind"),
    ("gust", "Gust forecast", "gust", "wind_unit", "max", "warn_gust", "crit_gust"),
    ("rain", "Rain forecast", "rain", "rain_unit", "sum", "warn_rain", "crit_rain"),
)


def _threshold_options() -> dict[str, Any]:
    """``warn_temp_above`` ... ``crit_rain``: numbers in the source's own units, unset = no item."""
    what = {"heat": "a forecast temperature at or above", "cold": "a forecast temperature at or below",
            "wind": "a forecast wind speed at or above", "gust": "a forecast gust at or above",
            "rain": "forecast rain over the whole window at or above"}
    names = {"heat": "temperature above", "cold": "temperature below", "wind": "wind", "gust": "gusts",
             "rain": "rain"}
    out: dict[str, Any] = {}
    for n, (key, _title, _field, unit, _side, warn, crit) in enumerate(THRESHOLDS):
        for i, (name, word) in enumerate(((warn, "Warn"), (crit, "Critical"))):
            out[name] = {"type": "number", "title": f"{word}: {names[key]}",
                         "description": f"Problem for {what[key]} this, in the source's {unit.split('_')[0]} unit. "
                                        "Unset: off",
                         "x-ttywall": {"order": 14 + 2 * n + i, "advanced": True}}
            if key in ("wind", "gust", "rain"):
                out[name]["minimum"] = 0
    out["warn_hours"] = {"type": "integer", "minimum": 1, "maximum": 48, "default": 24, "title": "Thresholds look ahead",
                         "description": "Hours of the forecast the thresholds above judge (at most Forecast hours)",
                         "x-ttywall": {"order": 24, "advanced": True, "unit": "hours"}}
    return out


def forecast_items(config: Mapping[str, Any], facts: Mapping[str, Any]) -> list[Item]:
    """One item per configured threshold, from the weather data contract's ``hourly`` rows (``ok`` until crossed)."""
    hours = int(config.get("warn_hours") or 24)
    rows = [r for r in (wx.get(facts, "hourly") or [])[:hours] if isinstance(r, Mapping)]
    out: list[Item] = []
    for key, title, field, unit_fact, side, warn_key, crit_key in THRESHOLDS:
        warn, crit = config.get(warn_key), config.get(crit_key)
        if warn is None and crit is None:
            continue
        unit = str(facts.get(unit_fact) or "")
        values = [(float(r[field]), str(r.get("time") or "")) for r in rows
                  if isinstance(r.get(field), (int, float)) and not isinstance(r.get(field), bool)]
        labels = {"kind": "forecast", "threshold": key}
        if not values:
            out.append(Item(f"forecast/{key}", title, Severity.UNKNOWN, "no forecast values", labels=labels))
            continue
        if side == "sum":
            value, at = sum(v for v, _ in values), ""
        else:
            value, at = (min if side == "min" else max)(values, key=lambda t: t[0])
        digits = _rain_digits(unit) if side == "sum" else 1
        value = round(value, digits)  # judge what is shown: ten hours of 0.1 are 1.0, not 0.9999

        def crossed(limit: Any) -> bool:
            if limit is None:
                return False
            return value <= float(limit) if side == "min" else value >= float(limit)

        sev = Severity.CRIT if crossed(crit) else Severity.WARN if crossed(warn) else Severity.OK
        text = f"{_fmt(value, digits)} {unit}".strip()
        text += f" at {at[11:16]}" if len(at) >= 16 else ""
        out.append(Item(f"forecast/{key}", title, sev, f"{text} (next {len(rows)} h)", labels=labels))
    return out


LOCAL_ALERTS = ("canada", "meteoalarm")   # matched here, and re-read at least this often:
ALERT_EVERY = 300.0   # MeteoAlarm's terms: never more than 10 minutes behind, 5 on average
ALERT_KEEP = 600.0    # so alerts of an earlier answer are never shown longer than that
TEMP_UNITS = {"metric": "C", "imperial": "F"}
WIND_UNITS = {"kmh": "km/h", "ms": "m/s", "mph": "mph", "kn": "kn"}
DEFAULT_WIND = {"metric": "kmh", "imperial": "mph"}
RAIN_UNITS = {"metric": "mm", "imperial": "in"}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")

# WMO weather code -> (text, 4 letter tag, colour). The tag is plain ASCII, so every glyph profile shows it.
_CODES: dict[int, tuple[str, str, int]] = {
    0: ("Clear sky", "CLR", C_YELLOW), 1: ("Mainly clear", "CLR", C_YELLOW), 2: ("Partly cloudy", "PCLD", C_GREY),
    3: ("Overcast", "CLD", C_GREY), 45: ("Fog", "FOG", C_GREY), 48: ("Rime fog", "FOG", C_GREY),
    51: ("Light drizzle", "DRZL", C_CYAN), 53: ("Drizzle", "DRZL", C_CYAN), 55: ("Dense drizzle", "DRZL", C_CYAN),
    56: ("Freezing drizzle", "ICE", C_CYAN), 57: ("Freezing drizzle", "ICE", C_CYAN),
    61: ("Light rain", "RAIN", C_CYAN), 63: ("Rain", "RAIN", C_CYAN), 65: ("Heavy rain", "RAIN", C_CYAN),
    66: ("Freezing rain", "ICE", C_CYAN), 67: ("Freezing rain", "ICE", C_CYAN),
    71: ("Light snow", "SNOW", C_WHITE), 73: ("Snow", "SNOW", C_WHITE), 75: ("Heavy snow", "SNOW", C_WHITE),
    77: ("Snow grains", "SNOW", C_WHITE), 80: ("Light showers", "SHWR", C_CYAN), 81: ("Showers", "SHWR", C_CYAN),
    82: ("Violent showers", "SHWR", C_CYAN), 85: ("Snow showers", "SNOW", C_WHITE),
    86: ("Heavy snow showers", "SNOW", C_WHITE), 95: ("Thunderstorm", "TSTM", C_YELLOW),
    96: ("Thunderstorm, hail", "TSTM", C_RED), 99: ("Thunderstorm, hail", "TSTM", C_RED),
}


def describe(code: Any) -> tuple[str, str, int]:
    """(text, tag, colour) of a WMO weather code; an unknown code is shown as such, never guessed."""
    if isinstance(code, int) and not isinstance(code, bool) and code in _CODES:
        return _CODES[code]
    return ("Unknown", "?", C_GREY)


def compass(deg: Any) -> str:
    if isinstance(deg, bool) or not isinstance(deg, (int, float)):
        return ""
    return COMPASS[int((float(deg) % 360) / 22.5 + 0.5) % 16]


def _num(v: Any, what: str, *, optional: bool = False) -> float | None:
    if v is None and optional:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise ValueError(f"number expected for {what}")
    return float(v)


def _round(v: float | None, n: int = 1) -> float | None:
    return None if v is None else round(v, n)


def _rain_digits(unit: str) -> int:
    """Decimals of a rain amount: a tenth of an inch is too coarse."""
    return 2 if unit.lower() in ("in", "inch") else 1


def _hour(h: Mapping[str, Any], block: Any, rdig: int) -> dict[str, Any]:
    """One forecast hour; feels-like, rain amount and wind only when the answer has them."""
    out = {"time": h["time"], "temp": _round(h["temperature_2m"]), "pop": h["precipitation_probability"],
           "code": h["weather_code"]}
    at = block["time"].index(h["time"])
    day = block.get("is_day")
    if isinstance(day, list) and at < len(day) and day[at] in (0, 1):
        out["is_day"] = bool(day[at])
    for key, name, digits in (("feels", "apparent_temperature", 1), ("rain", "precipitation", rdig),
                              ("wind", "wind_speed_10m", 1), ("gust", "wind_gusts_10m", 1)):
        col = block.get(name)
        v = col[at] if isinstance(col, list) and at < len(col) else None
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[key] = _round(v, digits)
    return out


def _sun_facts(daily: Any, offset: Any) -> dict[str, Any]:
    """Today's ``sunrise_ts``/``sunset_ts`` and how the day's length changes (minutes, to tomorrow) from the daily
    block's local times. Missing or odd values give nothing."""
    off = offset if isinstance(offset, (int, float)) else 0
    days = []
    try:
        for rise, sset in list(zip(daily["sunrise"], daily["sunset"]))[:2]:
            a, b = (datetime.fromisoformat(x).replace(tzinfo=timezone.utc).timestamp() - off for x in (rise, sset))
            if not a < b:
                break
            days.append((int(a), int(b)))
    except (KeyError, TypeError, ValueError):
        pass
    if not days:
        return {}
    out: dict[str, Any] = {"sunrise_ts": days[0][0], "sunset_ts": days[0][1]}
    if len(days) > 1:
        out["day_length_change"] = round(((days[1][1] - days[1][0]) - (days[0][1] - days[0][0])) / 60)
    return out


def _series(block: Any, names: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
    """Rows of an Open-Meteo column block ``{"time": [...], "<name>": [...]}``; missing values stay None."""
    if not isinstance(block, dict) or not isinstance(block.get("time"), list):
        raise ValueError("forecast block expected")
    times = block["time"]
    cols = {n: block.get(n) for n in names}
    rows = []
    for i, t in enumerate(times[:limit]):
        if not isinstance(t, str):
            raise ValueError("time string expected")
        row: dict[str, Any] = {"time": t}
        for n, col in cols.items():
            v = col[i] if isinstance(col, list) and i < len(col) else None
            row[n] = None if v is None else _num(v, n) if n != "weather_code" else int(_num(v, n) or 0)
        rows.append(row)
    return rows


def _when(v: Any) -> float | None:
    if not isinstance(v, str):
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _fmt(v: float | None, digits: int = 0) -> str:
    if v is None:
        return "-"
    s = f"{v:.{digits}f}"
    return "0" if s in ("-0", "-0.0") else s


class WeatherPlugin(Plugin):
    api = 1
    name = "weather"
    title = "Weather (Open-Meteo)"
    category = "weather"
    page_scenes = ("weather", "daypicture")
    summary = "Current conditions, hourly and daily forecast from Open-Meteo, optional official weather alerts."
    keywords = ("forecast", "temperature", "rain", "wind", "open-meteo", "nws", "meteoalarm",
                "environment canada", "alerts")
    provides = ("weather",)   # the weather data contract (docs/weather-contract.md)
    weather_fields = frozenset({
        "temperature", "feels_like", "humidity", "pressure", "pressure_trend", "pressure_tendency", "wind", "wind_gust",
        "wind_dir", "rain_today", "cloud_cover", "condition", "condition_code", "observed_ts", "temp_high", "temp_low", "hourly", "daily",
        "sunrise_ts", "sunset_ts", "day_length_change",
        "aqi", "aqi_scale", "pm2_5", "pm10", "ozone", "no2", "so2", "pollen_tree", "pollen_grass", "pollen_weed"})
    default_interval = 900.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "maxLength": 40, "title": "Place name",
                     "description": "Shown on the current widget. Empty: Weather (never the coordinates)",
                     "x-ttywall": {"order": 3}},
            "units": {"enum": ["metric", "imperial"], "default": "metric", "title": "Units",
                      "description": "metric: C, km/h, mm. imperial: F, mph, inch", "x-ttywall": {"order": 4}},
            "wind_unit": {"enum": ["kmh", "ms", "mph", "kn"], "title": "Wind speed unit",
                          "description": "Empty: km/h (metric) or mph (imperial)", "x-ttywall": {"order": 5}},
            "timezone": {"type": "string", "default": "auto", "maxLength": 64, "title": "Time zone",
                         "description": "IANA name such as Europe/Paris, or auto (the place's own zone)",
                         "x-ttywall": {"order": 6}},
            "days": {"type": "integer", "minimum": 1, "maximum": 16, "default": 7, "title": "Forecast days",
                     "x-ttywall": {"order": 7}},
            "hours": {"type": "integer", "minimum": 1, "maximum": 48, "default": 24, "title": "Forecast hours",
                      "x-ttywall": {"order": 8}},
            "alerts": {"enum": ["none", "nws", "canada", "meteoalarm"], "default": "none", "title": "Weather alerts",
                       "description": "Official alerts for the place, each one an item (a problem from warn up). nws: "
                                      "US National Weather Service. canada: Environment Canada (matched here, the place "
                                      "is not sent). meteoalarm: Europe; also set the country and the secret warning "
                                      "area. MeteoAlarm: time delays between this display and www.meteoalarm.org are "
                                      "possible",
                       "x-ttywall": {"order": 9}},
            "alert_country": {"enum": list(wa.METEOALARM_COUNTRIES), "title": "MeteoAlarm country",
                              "description": "With alerts: meteoalarm. Only the country is in the request",
                              "x-ttywall": {"order": 10}},
            "alert_language": {"enum": ["en", "fr"], "default": "en", "title": "Alert language (Canada)",
                               "description": "Language of Environment Canada alerts. MeteoAlarm is English",
                               "x-ttywall": {"order": 10}},
            "alert_severity": {"type": "object", "additionalProperties": False, "title": "Alert severity mapping",
                               "description": "What each alert severity means here; ok hides that alert. MeteoAlarm "
                                              "yellow is moderate, orange severe, red extreme; Canada yellow, orange and "
                                              "red the same, else warning severe, watch and advisory moderate, "
                                              "statement minor",
                               "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                              for k, d in ALERT_DEFAULTS.items()},
                               "x-ttywall": {"order": 10, "advanced": True}},
            "air_quality": {"type": "boolean", "default": False, "title": "Air quality and pollen",
                            "description": "Also ask the Open-Meteo air quality service (one more request per poll, the same "
                                           "place) for the air quality index, particles and gases and, in Europe, pollen",
                            "x-ttywall": {"order": 9}},
            "aqi_scale": {"enum": ["eu", "us"], "default": "eu", "title": "Air quality index",
                          "description": "eu: the European index (0-100 and above). us: the US AQI (0-500)",
                          "x-ttywall": {"order": 9}},
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "Open-Meteo URL",
                    "description": "Only for your own Open-Meteo server", "x-ttywall": {"order": 11, "advanced": True}},
            "nws_url": {"type": "string", "format": "uri", "default": DEFAULT_NWS_URL, "title": "NWS URL",
                        "x-ttywall": {"order": 12, "advanced": True}},
            "canada_url": {"type": "string", "format": "uri", "default": wa.DEFAULT_CANADA_URL,
                           "title": "Environment Canada URL", "x-ttywall": {"order": 12, "advanced": True}},
            "meteoalarm_url": {"type": "string", "format": "uri", "default": wa.DEFAULT_METEOALARM_URL,
                               "title": "MeteoAlarm feeds URL", "x-ttywall": {"order": 12, "advanced": True}},
            "air_url": {"type": "string", "format": "uri", "default": DEFAULT_AIR_URL, "title": "Air quality URL",
                        "description": "Only for your own Open-Meteo server", "x-ttywall": {"order": 13, "advanced": True}},
            "nws_events": {"type": "array", "maxItems": 50, "items": {"type": "string", "maxLength": 100},
                           "title": "NWS: only these events",
                           "description": "With alerts: nws. One event name per line, * allowed (Tornado Warning, "
                                          "*Flood*). Empty: all events", "x-ttywall": {"order": 10, "advanced": True}},
            "nws_events_ignore": {"type": "array", "maxItems": 50, "items": {"type": "string", "maxLength": 100},
                                  "title": "NWS: ignore these events",
                                  "description": "Same form; wins over the list above",
                                  "x-ttywall": {"order": 10, "advanced": True}},
            **_threshold_options(),
        },
    }

    secrets = {"location": "The place as 'lat,lon' in decimal degrees, e.g. 48.8584,2.2945, or a grid square (locator, such "
                           "as JJ00aa; 6 or more characters are better for local weather) (required; write-only, "
                           "sent only to Open-Meteo and, with alerts: nws, to NWS)",
               "api_key": "An Open-Meteo customer API key (needed for commercial use); requests then go to the customer hosts",
               "alert_area": "For alerts: meteoalarm: your warning area, as the area code (EMMA_ID, such as XX001) or the "
                             "area name as MeteoAlarm writes it; several separated by ';' (write-only, matched here, "
                             "never sent)"}

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        if options.get("alerts") == "meteoalarm" and not options.get("alert_country"):
            return ["alert_country"], "choose the country for MeteoAlarm alerts"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._last_alerts: tuple[float, list[Item]] = (float("-inf"), [])   # Canada, MeteoAlarm: the last good answer

    async def _get(self, ctx: Context, what: str, url: str, params: Mapping[str, str], accept: str) -> Any:
        with private_url(what):  # the query is the place
            async with ctx.http().get(url, params=params, headers={"User-Agent": USER_AGENT, "Accept": accept}) as r:
                if r.status == 400 and "apikey" in params and b"API key" in await r.read():
                    raise AuthError(f"{what} rejected the API key")
                if r.status != 200:
                    reason = ""
                    if what == "Open-Meteo":
                        try:
                            body = await r.json(content_type=None)
                            if isinstance(body, dict) and isinstance(body.get("reason"), str):
                                reason = body["reason"][:100]
                                for v in params.values():  # never echo the place (or any value we sent) into an error
                                    if len(v) > 3 and v in reason:
                                        reason = reason.replace(v, "...")
                                reason = ": " + reason
                        except ValueError:
                            pass
                    raise ConnectionError(f"{what} answered HTTP {r.status}{reason}")
                try:
                    return await r.json(content_type=None)
                except ValueError:
                    raise ValueError(f"{what} answered non-JSON") from None

    @staticmethod
    def _open_meteo(ctx: Context, kind: str, option: str, default: str) -> tuple[str, dict[str, str]]:
        """``(base URL, extra parameters)``: with the ``api_key`` secret the customer host, unless the URL option names
        another server (which then gets the key too)."""
        host, extra = om.endpoint(kind, ctx.secret("api_key"))
        url = str(ctx.config.get(option) or default).rstrip("/")
        return (host if url == default else url), extra

    async def run(self, ctx: Context) -> None:
        """The default loop, except that Canada and MeteoAlarm alerts are re-read every few minutes in between the
        (slower) weather polls."""
        if ctx.config.get("alerts") not in LOCAL_ALERTS or ctx.interval <= ALERT_EVERY:
            await super().run(ctx)
            return
        steps = math.ceil(ctx.interval / ALERT_EVERY)
        while True:
            items, facts, lat, lon = await self._weather(ctx)
            for step in range(steps):
                ctx.publish(await self._with_alerts(ctx, items, facts, lat, lon))
                await asyncio.sleep(ctx.interval / steps)

    async def poll(self, ctx: Context) -> Snapshot:
        return await self._with_alerts(ctx, *await self._weather(ctx))

    async def _weather(self, ctx: Context) -> tuple[list[Item], dict[str, Any], float, float]:
        cfg = ctx.config
        units = cfg.get("units") or "metric"
        wind = cfg.get("wind_unit") or DEFAULT_WIND[units]
        hours, days = int(cfg.get("hours") or 24), int(cfg.get("days") or 7)
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("the location secret is not set (lat,lon in decimal degrees, or a grid square)")
        lat, lon = parse_location(loc)
        remember_home(ctx.id, (lat, lon))   # process memory only: the sky of the day picture (#827)
        params = {
            "latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "timezone": str(cfg.get("timezone") or "auto"),
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,precipitation,weather_code,"
                       "pressure_msl,wind_speed_10m,wind_direction_10m,wind_gusts_10m,cloud_cover",
            "hourly": "temperature_2m,precipitation_probability,weather_code,pressure_msl,apparent_temperature,"
                      "precipitation,wind_speed_10m,wind_gusts_10m,is_day",
            "past_hours": "3",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                     "precipitation_probability_max,sunrise,sunset",
            "temperature_unit": "fahrenheit" if units == "imperial" else "celsius", "wind_speed_unit": wind,
            "precipitation_unit": "inch" if units == "imperial" else "mm",
            "forecast_days": str(days), "forecast_hours": str(hours),
        }
        base, extra = self._open_meteo(ctx, "forecast", "url", DEFAULT_URL)
        body = await self._get(ctx, "Open-Meteo", f"{base}/v1/forecast", {**params, **extra}, "application/json")
        try:
            facts = self._facts(body, units, wind, hours, days, cfg.get("name"))
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Open-Meteo ({type(e).__name__})") from None
        facts.update(credit="Open-Meteo.com", licence="CC BY 4.0", credit_required=True)     # #805
        items = [Item("current", str(facts["place"]), Severity.OK,
                      f"{_fmt(facts['temperature'])}{facts['temp_unit']} {facts['condition']}", labels={"kind": "weather"})]
        items += forecast_items(cfg, facts)
        if cfg.get("air_quality"):
            facts.update(await self._air(ctx, lat, lon, str(cfg.get("aqi_scale") or "eu")))
        facts["strip"] = f"{_fmt(facts['temperature'])}{facts['temp_unit']} {facts['condition']}"
        return items, facts, lat, lon

    async def _with_alerts(self, ctx: Context, items: list[Item], facts: Mapping[str, Any], lat: float,
                           lon: float) -> Snapshot:
        provider = ctx.config.get("alerts")
        items, facts = list(items), dict(facts)
        if provider in ("nws", *LOCAL_ALERTS):
            if provider == "nws":
                alert_items, alerts_error = await self._nws(ctx, lat, lon)
            else:
                alert_items, alerts_error = await self._local_alerts(ctx, str(provider), lat, lon)
                facts["alerts_source"] = wa.source_line(str(provider), str(ctx.config.get("alert_country") or ""))
            items += alert_items
            facts["alerts"] = len(alert_items)
            if alerts_error:
                facts["alerts_error"] = alerts_error
                items.append(Item("alerts", "alerts", Severity.UNKNOWN, alerts_error, labels={"kind": "alerts"}))
        return Snapshot(items=tuple(items), facts=facts)

    async def _local_alerts(self, ctx: Context, provider: str, lat: float, lon: float) -> tuple[list[Item], str]:
        """Environment Canada or MeteoAlarm alerts; a failure is text, like ``_nws``. One missed answer does not take
        the alerts (and their acknowledgements) away: the last ones stay, for at most ``ALERT_KEEP``."""
        out, error = await self._read_local(ctx, provider, lat, lon)
        if not error:
            self._last_alerts = (self._now(), out)
        elif self._now() - self._last_alerts[0] < ALERT_KEEP:
            out = self._last_alerts[1]
        return out, error

    async def _read_local(self, ctx: Context, provider: str, lat: float, lon: float) -> tuple[list[Item], str]:
        sev = {**ALERT_DEFAULTS, **(ctx.config.get("alert_severity") or {})}
        what = "Environment Canada" if provider == "canada" else "MeteoAlarm"
        try:
            if provider == "canada":
                out = await wa.canada(ctx, lat, lon, sev, str(ctx.config.get("alert_language") or "en"),
                                      self._now(), USER_AGENT)
            else:
                areas = {wa.text(a, wa.AREA_MAX).casefold() for a in (ctx.secret("alert_area") or "").split(";") if a.strip()}
                if not areas:
                    return [], "the alert_area secret is not set"
                out = await wa.meteoalarm(ctx, str(ctx.config.get("alert_country") or ""), areas, sev, self._now(),
                                          USER_AGENT)
        except ConnectionError as e:
            return [], str(e)
        except (aiohttp.ClientError, TimeoutError):
            return [], f"{what} could not be reached"
        except (KeyError, TypeError, AttributeError, ValueError, SyntaxError, RecursionError):
            return [], f"{what} answered something unexpected"
        return sorted(out, key=lambda i: (-int(i.severity), i.key))[:MAX_ALERTS], ""

    def _facts(self, body: Any, units: str, wind: str, hours: int, days: int, name: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("object expected")
        cur = body["current"]
        if not isinstance(cur, dict) or not isinstance(cur.get("time"), str):
            raise ValueError("current block expected")
        temp = _num(cur["temperature_2m"], "temperature")
        code = cur.get("weather_code")
        code = None if code is None else int(_num(code, "weather_code"))
        condition = describe(code)[0]
        hourly = [h for h in _series(body.get("hourly"), ("temperature_2m", "precipitation_probability", "weather_code"),
                                     10_000) if h["time"][:13] >= cur["time"][:13]][:hours]
        daily = _series(body.get("daily"), ("weather_code", "temperature_2m_max", "temperature_2m_min",
                                            "precipitation_sum", "precipitation_probability_max"), days)
        for d in daily:
            date.fromisoformat(d["time"][:10])  # a bad date is a malformed answer
        today = daily[0] if daily else {}
        ptrend = self._tendency(body.get("hourly"), cur["time"])
        place = str(name).strip() if name and str(name).strip() else "Weather"
        rdig = _rain_digits(RAIN_UNITS[units])
        facts: dict[str, Any] = {
            "place": place, "temperature": _round(temp), "apparent": _round(_num(cur.get("apparent_temperature"), "apparent", optional=True)),
            "humidity": _round(_num(cur.get("relative_humidity_2m"), "humidity", optional=True), 0),
            "wind": _round(_num(cur.get("wind_speed_10m"), "wind", optional=True)),
            "wind_gust": _round(_num(cur.get("wind_gusts_10m"), "gust", optional=True)),
            "wind_dir": _round(_num(cur.get("wind_direction_10m"), "wind direction", optional=True), 0),
            "precipitation": _round(_num(cur.get("precipitation"), "precipitation", optional=True), rdig),
            "pressure": _round(_num(cur.get("pressure_msl"), "pressure", optional=True), 0),
            "is_day": None if cur.get("is_day") is None else bool(cur["is_day"]), "weather_code": code, "condition": condition,
            "high": _round(today.get("temperature_2m_max")), "low": _round(today.get("temperature_2m_min")),
            "rain_chance": today.get("precipitation_probability_max"),
            "temp_unit": TEMP_UNITS[units], "wind_unit": WIND_UNITS[wind], "rain_unit": RAIN_UNITS[units],
            "observed": cur["time"],
            "hourly": [_hour(h, body.get("hourly"), rdig) for h in hourly],
            "daily": [{"date": d["time"][:10], "high": _round(d["temperature_2m_max"]), "low": _round(d["temperature_2m_min"]),
                       "rain": _round(d["precipitation_sum"], rdig), "pop": d["precipitation_probability_max"],
                       "code": d["weather_code"]} for d in daily],
        }
        facts.update(pressure_unit="hPa", condition_code=wx.condition_from_wmo(code),
                     cloud_cover=_round(_num(cur.get("cloud_cover"), "cloud cover", optional=True), 0),
                     rain_today=_round(today.get("precipitation_sum"), rdig))
        if ptrend[0] is not None:
            facts.update(pressure_tendency=ptrend[0], pressure_trend=ptrend[1])
        offset = body.get("utc_offset_seconds")
        facts.update(_sun_facts(body.get("daily"), offset))
        try:
            local = datetime.fromisoformat(cur["time"])
            facts["observed_ts"] = int(local.replace(tzinfo=timezone.utc).timestamp() - (offset if isinstance(offset, (int, float)) else 0))
        except ValueError:
            pass
        return wx.alias(facts)

    @staticmethod
    def _tendency(block: Any, now: str) -> tuple[int | None, float | None]:
        """WMO tendency code and 3 h change from the hourly sea-level pressure (hours -3 to now; the middle is the mean
        of the two hours around 1.5 h ago). None when the answer has no such hours."""
        try:
            times, col = block["time"], block["pressure_msl"]
            at = {t[:13]: v for t, v in zip(times, col) if isinstance(t, str)}
            h = datetime.fromisoformat(now).replace(minute=0, second=0, microsecond=0)
            key = lambda n: (h - timedelta(hours=n)).isoformat()[:13]
            v = [at.get(key(n)) for n in (3, 2, 1, 0)]
            if any(x is None for x in v):
                return None, None
            return wx.tendency_from_series(v[0], (v[1] + v[2]) / 2, v[3])
        except (KeyError, TypeError, AttributeError, ValueError):
            return None, None

    async def _air(self, ctx: Context, lat: float, lon: float, scale: str) -> dict[str, Any]:
        """Air quality and pollen facts (``current`` of the Open-Meteo air quality service). A failure is reported as the
        fact ``air_error`` (the weather itself is still good); pollen is only there for Europe, so a missing value is
        simply left out."""
        key = "us_aqi" if scale == "us" else "european_aqi"
        cur = ("pm10,pm2_5,ozone,nitrogen_dioxide,sulphur_dioxide,alder_pollen,birch_pollen,olive_pollen,grass_pollen,"
               "mugwort_pollen,ragweed_pollen")
        base, extra = self._open_meteo(ctx, "air", "air_url", DEFAULT_AIR_URL)
        try:
            body = await self._get(ctx, "Open-Meteo air quality", f"{base}/v1/air-quality",
                                   {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "current": f"{key},{cur}", **extra},
                                   "application/json")
            c = body["current"]
            if not isinstance(c, dict):
                raise ValueError("object expected")

            def v(name: str) -> float | None:
                x = c.get(name)
                return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 else None

            def total(*names: str) -> float | None:
                vals = [x for x in (v(n) for n in names) if x is not None]
                return _round(sum(vals), 0) if vals else None

            out = {"aqi": _round(v(key), 0), "aqi_scale": "us" if scale == "us" else "eu", "pm2_5": _round(v("pm2_5")),
                   "pm10": _round(v("pm10")), "ozone": _round(v("ozone"), 0), "no2": _round(v("nitrogen_dioxide")),
                   "so2": _round(v("sulphur_dioxide")),
                   "pollen_tree": total("alder_pollen", "birch_pollen", "olive_pollen"),
                   "pollen_grass": total("grass_pollen"), "pollen_weed": total("mugwort_pollen", "ragweed_pollen")}
            return {k: x for k, x in out.items() if x is not None}
        except (ConnectionError, AuthError) as e:
            return {"air_error": str(e)}
        except (KeyError, TypeError, AttributeError, ValueError):
            return {"air_error": "Open-Meteo air quality answered something unexpected"}

    async def _nws(self, ctx: Context, lat: float, lon: float) -> tuple[list[Item], str]:
        """Active NWS alerts as items. A failure is reported as text (the weather itself is still good)."""
        sev = {**ALERT_DEFAULTS, **(ctx.config.get("alert_severity") or {})}
        base = str(ctx.config.get("nws_url") or DEFAULT_NWS_URL).rstrip("/")
        try:
            body = await self._get(ctx, "NWS", f"{base}/alerts/active", {"point": f"{lat:.4f},{lon:.4f}"},
                                   "application/geo+json")
            out = wa.nws_items(body, sev, ctx.config.get("nws_events") or [], ctx.config.get("nws_events_ignore") or [])
        except ConnectionError as e:
            return [], str(e)
        except (KeyError, TypeError, AttributeError, ValueError):
            return [], "NWS answered something unexpected"
        return out, ""

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        f = snap.facts
        extra = f", {f['alerts']} alerts" if "alerts" in f else ""
        if f.get("alerts_error"):
            extra = f"; alerts: {f['alerts_error']}"
        return f"connected; {f['place']}: {_fmt(f['temperature'])}{f['temp_unit']} {f['condition']}{extra}"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _val(v: Any, unit: str = "", digits: int = 0) -> str:
    return "-" if v is None else f"{_fmt(v, digits)}{unit}"


def _rain_now(f: Mapping[str, Any]) -> str:
    """The rain now: the amount, or a station's rate when it has no amount."""
    unit, rate = str(f["rain_unit"]), f.get("rain_rate")
    if f.get("precipitation") is None and rate is not None:
        return _val(rate, f" {unit}/h", _rain_digits(unit))
    return _val(f.get("precipitation"), " " + unit, _rain_digits(unit))


def _rain_today(f: Mapping[str, Any]) -> list[tuple[str, int, bool]]:
    """Today's rain amount (the contract's ``rain_today``) and the chance of rain, after the rain now."""
    parts: list[tuple[str, int, bool]] = []
    total, chance = wx.get(f, "rain_today"), f.get("rain_chance")
    if total is not None:
        parts += [("  today ", C_DIM, False), (_val(total, " " + f["rain_unit"], _rain_digits(f["rain_unit"])), C_WHITE, False)]
    if chance is not None:
        parts.append((f"  {_val(chance, '%')} chance" if total is not None else f"  {_val(chance, '%')} today", C_DIM, False))
    return parts


class CurrentWidget:
    """Place, temperature and condition, feels-like, humidity, wind, rain, today's high/low, alerts."""

    unit_quantities = ("temp", "wind", "rain")
    options_schema = {"type": "object", "properties": {**boxunits.unit_options(*unit_quantities)}}
    size_hints = SizeHints((30, 6), (44, 8), (100, 20), "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "temperature" not in f:
            notice(canvas, view, "no data")
            return
        tu = f["temp_unit"]
        text, tag, colour = describe(f.get("weather_code"))
        if "weather_code" not in f:   # a local station reports no sky condition: say nothing, not "Unknown"
            text = ""
        feels = wx.get(f, "feels_like")
        lines: list[list[tuple[str, int, bool]]] = [
            [(str(f["place"]), C_DIM, False)],
            [(f"{_val(f['temperature'], tu)}", temp_colour(f["temperature"], tu), True), ("  " + text, colour, False)],
            [("feels ", C_DIM, False), (_val(feels, tu), temp_colour(feels, tu), False), ("  humidity ", C_DIM, False),
             (_val(f.get("humidity"), "%"), C_WHITE, False)],
            [("wind ", C_DIM, False), (f"{_val(f.get('wind'))} {f['wind_unit']} {compass(f.get('wind_dir'))}".rstrip(), C_WHITE, False)]
            + ([(f"  gust {_val(f['wind_gust'])}", C_DIM, False)] if f.get("wind_gust") is not None else []),
            [("rain ", C_DIM, False), (_rain_now(f), C_WHITE, False)] + _rain_today(f),
        ]
        if any(k in f for k in ("high", "low", "temp_high", "temp_low")):   # a local station has neither
            lines.append([("today ", C_DIM, False), ("high ", C_WHITE, False),
                          (_val(f.get("high"), tu), temp_colour(f.get("high"), tu), False), ("  low ", C_WHITE, False),
                          (_val(f.get("low"), tu), temp_colour(f.get("low"), tu), False)])
        n = f.get("alerts")
        if n:
            worst = max((i.severity for i in view.items if i.labels.get("kind") == "alert"), default=Severity.INFO)
            lines.append([(f"{n} weather alert{'s' if n != 1 else ''}", C_RED if worst >= Severity.CRIT else C_YELLOW, True)])
        if f.get("alerts_error"):
            lines.append([("alerts unavailable", C_GREY, False)])
        stale = view.status.state.value != "fresh" and view.age is not None
        if stale:
            lines.append([(f"data {int(view.age // 60)}m old", C_GREY, False)])
        if n and f.get("alerts_source"):   # last: a small box drops this line, not the age
            lines.append([(str(f["alerts_source"]), C_DIM, False)])
        y0 = 0
        if canvas.h >= len(lines) + 3 and canvas.w >= 24 and f.get("temperature") is not None:
            # Room to spare: the temperature in big digits (#90), unit and condition beside it.
            avail = min(canvas.h - len(lines) - 1, max(3, canvas.h // 3))
            label_w = max(len(tu), len(text)) + 2
            ramp = temp_colour(f["temperature"], tu)
            drawn = draw_big(canvas, 0, 1, _fmt(f["temperature"]), ramp, canvas.w - min(label_w, canvas.w // 3),
                             avail, max_scale=6)
            if drawn:
                bw, bh = drawn
                _line(canvas, 0, [lines[0]])
                if bw + 2 < canvas.w:
                    canvas.text_ellipsis(bw + 2, 1, tu, canvas.w - bw - 2, ramp, bold=True)
                    if bh > 1:
                        canvas.text_ellipsis(bw + 2, 2, text, canvas.w - bw - 2, colour)
                    else:
                        canvas.text_ellipsis(bw + 2 + len(tu) + 1, 1, text, canvas.w - bw - 3 - len(tu), colour)
                y0, lines = 1 + bh + (1 if canvas.h - 1 - bh > len(lines) - 2 else 0), lines[2:]
        _line(canvas, y0, lines)


def _line(canvas: Canvas, y0: int, lines: list[list[tuple[str, int, bool]]]) -> None:
    """Lines of (text, colour, bold) parts from row ``y0``, as far as the box goes."""
    for y, parts in enumerate(lines[: max(0, canvas.h - y0)], y0):
        x = 0
        for text_, fg, bold in parts:
            if x >= canvas.w:
                break
            x += canvas.text_ellipsis(x, y, text_, canvas.w - x, fg, bold=bold)


def _strip(canvas: Canvas, cols: list[dict[str, Any]], cw: int, tu: str) -> None:
    """Columns of ``cw`` cells: label, temperature(s) in the ramp colours, tag and rain chance. Hours then get a
    sparkline of the temperatures; days (columns with ``range``) the rain amount and high/low bars on one scale."""
    n = max(0, min(len(cols), canvas.w // cw))
    for i, c in enumerate(cols[:n]):
        x = i * cw
        w = cw - 1
        canvas.text_ellipsis(x, 0, c["label"], w, C_DIM)
        if canvas.h > 1:
            canvas.text_ellipsis(x, 1, c["top"], w, temp_colour(c["temp"], tu), bold=True)
        if canvas.h > 2:
            canvas.text_ellipsis(x, 2, c["sub"], w, temp_colour(c.get("low"), tu, C_GREY))
        _, tag, colour = describe(c.get("code"))
        if canvas.h > 3:
            canvas.text_ellipsis(x, 3, tag, w, colour)
        if canvas.h > 4:
            canvas.text_ellipsis(x, 4, "-" if c.get("pop") is None else f"{_fmt(c['pop'])}%", w, C_CYAN)
        if canvas.h > 5 and c.get("rain"):
            canvas.text_ellipsis(x, 5, c["rain"], w, C_DIM)
    if any("range" in c for c in cols):
        if canvas.h > 6:
            draw_range_bars(canvas.sub(0, 6, canvas.w, canvas.h - 6), cw, [c.get("range") for c in cols[:n]], tu)
    elif canvas.h > 6 and n >= 3:
        vals = [c["temp"] for c in cols[:n] if c.get("temp") is not None]
        spark(canvas, 0, 6, len(vals), vals, V_SPARK, unit=tu, min_points=3)


class HourlyWidget:
    """Next hours as columns: hour, temperature, condition tag, rain chance, temperature sparkline.
    Options: ``step`` (hours between columns, default 3)."""

    unit_quantities = ("temp",)
    options_schema = {"type": "object", "properties": {
        "step": {"type": "integer", "minimum": 1, "maximum": 24, "default": 3, "title": "Hours between columns"},
        **boxunits.unit_options(*unit_quantities)}}
    size_hints = SizeHints((30, 5), (60, 8), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.step = max(1, int(o.get("step") or 3))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        hours = f.get("hourly") or []
        if not hours:
            notice(canvas, view, "no forecast" if view.items else "no data")
            return
        tu = f["temp_unit"]
        cols = [{"label": h["time"][11:13] + ":00", "top": _val(h["temp"], tu), "sub": "", "code": h["code"],
                 "pop": h["pop"], "temp": h["temp"]} for h in hours[:: self.step]]
        _strip(canvas, cols, 6, tu)


class DailyWidget:
    """Next days as columns: weekday, high, low, condition tag, rain chance, sparkline of the highs."""

    unit_quantities = ("temp", "rain")
    options_schema = {"type": "object", "properties": {**boxunits.unit_options(*unit_quantities)}}
    size_hints = SizeHints((32, 5), (60, 8), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        days = f.get("daily") or []
        if not days:
            notice(canvas, view, "no forecast" if view.items else "no data")
            return
        tu, ru = f["temp_unit"], str(f.get("rain_unit") or "")
        cols = [{"label": WEEKDAYS[date.fromisoformat(d["date"]).weekday()] + d["date"][8:10].rjust(3),
                 "top": _val(d["high"], tu), "sub": _val(d["low"], tu), "code": d["code"], "pop": d["pop"],
                 "temp": d["high"], "low": d["low"],
                 "rain": "" if d.get("rain") is None else f"{d['rain']:.{_rain_digits(ru)}f} {ru}".rstrip(),
                 "range": (d["low"], d["high"]) if d["low"] is not None and d["high"] is not None else None}
                for d in days]
        _strip(canvas, cols, 8, tu)


WeatherPlugin.widgets = {"current": CurrentWidget, "hourly": HourlyWidget, "daily": DailyWidget,
                         "problems": ProblemsWidget, **wpro.widgets_for(WeatherPlugin.weather_fields)}   # #568 panels
