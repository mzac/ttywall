"""metno plugin: current conditions and forecast from the Norwegian Meteorological Institute (api.met.no,
Locationforecast 2.0 "compact"), filling the weather data contract (docs/weather-contract.md, #587).

Read-only: one ``GET <url>/weatherapi/locationforecast/2.0/compact?lat=..&lon=..`` per poll. MET Norway requires an
identifying User-Agent (no personal data) and asks for coordinates of at most four decimals. The place is the
write-only secret ``location``; it is never put in facts, items, logs or error texts.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import ttywall.plugins._weather as wx
import ttywall.plugins._weather_pro as wpro
from ttywall.plugin_api import Context, Item, Plugin, Severity, Snapshot
from ttywall.plugins._adsb import remember_home
from ttywall.plugins._common import ProblemsWidget, parse_location, private_url
import ttywall.plugins.weather as ow

DEFAULT_URL = "https://api.met.no"
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
MIN_INTERVAL = 300.0  # MET Norway's terms: no more often than needed; the forecast changes about hourly
MS_TO = {"kmh": 3.6, "ms": 1.0, "mph": 2.236936, "kn": 1.943844}

# symbol_code (without _day/_night/_polartwilight) -> the WMO code the shared widgets describe
_SYMBOLS = {"clearsky": 0, "fair": 1, "partlycloudy": 2, "cloudy": 3, "fog": 45, "lightrain": 61, "rain": 63,
            "heavyrain": 65, "lightrainshowers": 80, "rainshowers": 81, "heavyrainshowers": 82, "lightsleet": 66,
            "sleet": 67, "heavysleet": 67, "lightsleetshowers": 66, "sleetshowers": 67, "heavysleetshowers": 67,
            "lightsnow": 71, "snow": 73, "heavysnow": 75, "lightsnowshowers": 85, "snowshowers": 85,
            "heavysnowshowers": 86}


def wmo_of_symbol(symbol: Any) -> int | None:
    """met.no ``symbol_code`` -> WMO weather code (None when absent or unknown; never guessed)."""
    if not isinstance(symbol, str) or not symbol:
        return None
    base = symbol.split("_")[0]
    if "thunder" in base:
        return 95
    return _SYMBOLS.get(base)


def _zone(name: Any) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("unknown time zone: use an IANA name such as Europe/Oslo") from None


def _n(v: Any) -> float | None:
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v else float(v)


class MetNoPlugin(Plugin):
    api = 1
    name = "metno"
    title = "Weather (MET Norway)"
    category = "weather"
    page_scenes = ("weather", "daypicture")
    summary = "Current conditions, hourly and daily forecast from MET Norway (api.met.no), no key."
    keywords = ("forecast", "temperature", "rain", "wind", "met.no", "yr", "norway")
    provides = ("weather",)
    weather_fields = frozenset({
        "temperature", "dew_point", "humidity", "pressure", "wind", "wind_dir", "cloud_cover", "condition",
        "condition_code", "observed_ts", "temp_high", "temp_low", "rain_today", "hourly", "daily"})
    default_interval = 1800.0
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
            "timezone": {"type": "string", "default": "UTC", "maxLength": 64, "title": "Time zone",
                         "description": "IANA name such as Europe/Oslo; forecast hours and days are cut in it",
                         "x-ttywall": {"order": 6}},
            "days": {"type": "integer", "minimum": 1, "maximum": 9, "default": 7, "title": "Forecast days",
                     "x-ttywall": {"order": 7}},
            "hours": {"type": "integer", "minimum": 1, "maximum": 48, "default": 24, "title": "Forecast hours",
                      "x-ttywall": {"order": 8}},
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "MET Norway URL",
                    "description": "Only for a proxy or mirror", "x-ttywall": {"order": 9, "advanced": True}},
        },
    }
    secrets = {"location": "The place as 'lat,lon' in decimal degrees, e.g. 59.9139,10.7522, or a grid square (locator, such "
                           "as JJ00aa; 6 or more characters are better for local weather) (required; write-only, "
                           "sent only to MET Norway, rounded to four decimals)"}

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "MET Norway asks not to poll more often than needed: use 5m or more"
        try:
            _zone(options.get("timezone"))
        except ValueError as e:
            return ["timezone"], str(e)
        return None

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("the location secret is not set (lat,lon in decimal degrees, or a grid square)")
        lat, lon = parse_location(loc)
        remember_home(ctx.id, (lat, lon))   # process memory only: the sky of the day picture (#827)
        _zone(cfg.get("timezone"))  # a bad option fails with its own message, not as "unexpected answer"
        base = str(cfg.get("url") or DEFAULT_URL).rstrip("/")
        params = {"lat": f"{lat:.4f}", "lon": f"{lon:.4f}"}
        with private_url("MET Norway"):
            async with ctx.http().get(f"{base}/weatherapi/locationforecast/2.0/compact", params=params,
                                      headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as r:
                if r.status not in (200, 203):  # 203: this API version is deprecated, the data is still valid
                    raise ConnectionError(f"MET Norway answered HTTP {r.status}")
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    raise ValueError("MET Norway answered non-JSON") from None
        try:
            facts = self._facts(body, cfg)
        except (KeyError, TypeError, AttributeError, ValueError, IndexError) as e:
            raise ValueError(f"unexpected answer from MET Norway ({type(e).__name__})") from None
        t, u = facts["temperature"], facts["temp_unit"]
        facts["strip"] = f"{ow._fmt(t)}{u} {facts['condition']}"
        facts.update(credit="MET Norway", licence="CC BY 4.0", credit_required=True)     # #805
        return Snapshot(items=(Item("current", str(facts["place"]), Severity.OK, facts["strip"],
                                    labels={"kind": "weather"}),), facts=facts)

    def _facts(self, body: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
        tz = _zone(cfg.get("timezone"))
        units = cfg.get("units") or "metric"
        wind = cfg.get("wind_unit") or ow.DEFAULT_WIND[units]
        hours, days = int(cfg.get("hours") or 24), int(cfg.get("days") or 7)
        imp = units == "imperial"
        temp = (lambda c: None if c is None else c * 9 / 5 + 32) if imp else (lambda c: c)
        rain = (lambda mm: None if mm is None else mm / 25.4) if imp else (lambda mm: mm)
        series = []
        for e in body["properties"]["timeseries"]:
            ts = datetime.fromisoformat(str(e["time"]).replace("Z", "+00:00"))
            series.append((ts, e["data"]))
        if not series:
            raise ValueError("no timeseries")
        now = datetime.fromtimestamp(self._now(), timezone.utc)
        cur_i = max([i for i, (ts, _) in enumerate(series) if ts <= now] or [0])
        ts0, d0 = series[cur_i]
        det = d0["instant"]["details"]
        nxt = d0.get("next_1_hours") or d0.get("next_6_hours") or d0.get("next_12_hours") or {}
        symbol = str((nxt.get("summary") or {}).get("symbol_code") or "")
        code = wmo_of_symbol(symbol)
        r1 = _n(temp(_n(det.get("air_temperature"))))
        if r1 is None:
            raise ValueError("air_temperature missing")
        ws = _n(det.get("wind_speed"))
        pr = _n(det.get("air_pressure_at_sea_level"))
        place = str(cfg.get("name")).strip() if cfg.get("name") and str(cfg.get("name")).strip() else "Weather"

        def rnd(v: float | None, n: int = 1) -> float | None:
            return None if v is None else round(v, n)

        def local(ts: datetime) -> datetime:
            return ts.astimezone(tz)

        hourly = []
        for ts, d in series[cur_i:]:
            if len(hourly) >= hours:
                break
            ins = d["instant"]["details"]
            n1 = d.get("next_1_hours") or d.get("next_6_hours") or {}
            sym = str((n1.get("summary") or {}).get("symbol_code") or "")
            row = {"time": local(ts).strftime("%Y-%m-%dT%H:%M"), "temp": rnd(temp(_n(ins.get("air_temperature")))),
                   "pop": (n1.get("details") or {}).get("probability_of_precipitation"),
                   "code": wmo_of_symbol(sym)}
            if sym.endswith(("_day", "_night")):
                row["is_day"] = sym.endswith("_day")
            ms = _n(ins.get("wind_speed"))
            amt = _n(((d.get("next_1_hours") or {}).get("details") or {}).get("precipitation_amount"))  # one hour only
            if ms is not None:
                row["wind"] = rnd(ms * MS_TO[wind])
            if amt is not None:
                row["rain"] = rnd(rain(amt), 2 if imp else 1)
            hourly.append(row)
        per_day: dict[date, dict[str, Any]] = {}
        covered: datetime | None = None  # end of the last period whose rain was counted (periods may overlap)
        for ts, d in series:
            lt = local(ts)
            day = per_day.setdefault(lt.date(), {"t": [], "rain": 0.0, "have_rain": False, "pop": None, "code": None,
                                                 "gap": 99, "until": 0})
            t_ = _n(d["instant"]["details"].get("air_temperature"))
            if t_ is not None:
                day["t"].append(t_)
            step, span = (d["next_1_hours"], 1) if d.get("next_1_hours") else (d.get("next_6_hours"), 6)
            if step:
                day["until"] = max(day["until"], lt.hour + span)
                if span == 6:  # the 6-hourly part of the feed: the period's extremes, not only the instants
                    det6 = step.get("details") or {}
                    day["t"] += [x for x in (_n(det6.get("air_temperature_max")), _n(det6.get("air_temperature_min")))
                                 if x is not None]
                amt = _n((step.get("details") or {}).get("precipitation_amount"))
                if covered is not None and ts < covered:
                    amt = None  # inside a 6-hour period already counted: do not count its hours again
                else:
                    covered = ts + timedelta(hours=span)
                if amt is not None:
                    day["rain"] += amt
                    day["have_rain"] = True
                p = _n((step.get("details") or {}).get("probability_of_precipitation"))
                if p is not None:
                    day["pop"] = max(day["pop"] or 0, p)
            six = d.get("next_6_hours") or d.get("next_12_hours") or d.get("next_1_hours") or {}
            sym = wmo_of_symbol((six.get("summary") or {}).get("symbol_code"))
            gap = abs(lt.hour - 12)
            if sym is not None and gap < day["gap"]:
                day["code"], day["gap"] = sym, gap
        today = local(now).date()
        daily = []
        for dd in sorted(per_day):
            if dd < today or len(daily) >= days:
                continue
            v = per_day[dd]
            if not v["t"] or (dd > today and v["until"] < 18):  # the feed's last day, cut short: no high/low of it
                continue
            daily.append({"date": dd.isoformat(), "high": rnd(temp(max(v["t"]))), "low": rnd(temp(min(v["t"]))),
                          "rain": rnd(rain(v["rain"]), 2 if imp else 1) if v["have_rain"] else None,
                          "pop": None if v["pop"] is None else int(v["pop"]), "code": v["code"]})
        t0 = daily[0] if daily and daily[0]["date"] == today.isoformat() else {}
        facts: dict[str, Any] = {
            "place": place, "temperature": rnd(r1), "humidity": rnd(_n(det.get("relative_humidity")), 0),
            "dew_point": rnd(temp(_n(det.get("dew_point_temperature")))),
            "wind": rnd(None if ws is None else ws * MS_TO[wind]), "wind_dir": rnd(_n(det.get("wind_from_direction")), 0),
            "pressure": rnd(pr, 0), "cloud_cover": rnd(_n(det.get("cloud_area_fraction")), 0),
            "weather_code": code, "condition": ow.describe(code)[0], "condition_code": wx.condition_from_wmo(code),
            "temp_high": t0.get("high"), "temp_low": t0.get("low"), "rain_today": t0.get("rain"),
            "rain_chance": t0.get("pop"),
            "temp_unit": ow.TEMP_UNITS[units], "wind_unit": ow.WIND_UNITS[wind], "rain_unit": ow.RAIN_UNITS[units],
            "pressure_unit": "hPa", "observed_ts": int(ts0.timestamp()), "observed": local(ts0).strftime("%Y-%m-%dT%H:%M"),
            "hourly": hourly, "daily": daily,
        }
        if symbol.endswith(("_day", "_night")):
            facts["is_day"] = symbol.endswith("_day")
        return wx.alias(facts)

    async def test(self, ctx: Context) -> str:
        f = (await self.poll(ctx)).facts
        return f"connected; {f['place']}: {ow._fmt(f['temperature'])}{f['temp_unit']} {f['condition']}"


MetNoPlugin.widgets = {"current": ow.CurrentWidget, "hourly": ow.HourlyWidget, "daily": ow.DailyWidget,
                       "problems": ProblemsWidget, **wpro.widgets_for(MetNoPlugin.weather_fields)}
