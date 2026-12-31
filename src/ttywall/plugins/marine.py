"""marine plugin: waves, swell, water temperature and coastal alerts for one place (docs/plugins/marine.md).

Read-only, GET only, a closed list of paths:

- ``/v1/marine`` of Open-Meteo (a wave model for open water, not a surf report);
- with a ``buoy``: ``/data/realtime2/<id>.txt`` and ``.spec`` of NOAA NDBC (``_ndbc.py``);
- with ``alerts: nws``: ``/alerts/active?point=<lat>,<lon>`` of the US National Weather Service, of which only the
  coastal events become items.

The place is the write-only secret ``location``: sent only to Open-Meteo and NWS, never in facts, items, logs or error
texts. Facts are in SI units (m, s, m/s, C, degrees from north); the widgets convert. Not for navigation or safety
decisions.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import aiohttp

import ttywall.core.shore as sh
import ttywall.plugins._ndbc as ndbc
import ttywall.plugins._openmeteo as om
import ttywall.plugins._tides as td
import ttywall.plugins._weather_alerts as wa
from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREY, C_RED, C_WHITE, C_YELLOW, V_SPARK, ProblemsWidget, draw_big,
                                     fmt_age, notice, parse_location, private_url, read_capped, spark)
from ttywall.plugins.tides import clock
from ttywall.plugins.weather import WEEKDAYS, compass

DEFAULT_BUOY_URL = "https://www.ndbc.noaa.gov"
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
MAX_BYTES = 4_000_000
FORECAST_EVERY = 1800.0          # the models update a few times a day
NO_DATA = "no marine data for this place"
NOTE = "Not for navigation or safety"
COASTAL_EVENTS = [
    "High Surf Advisory", "High Surf Warning", "Rip Current Statement", "Beach Hazards Statement",
    "Coastal Flood Advisory", "Coastal Flood Watch", "Coastal Flood Warning", "Small Craft Advisory", "Gale Watch",
    "Gale Warning", "Storm Surge Watch", "Storm Surge Warning", "Tsunami Advisory", "Tsunami Watch", "Tsunami Warning"]
# fact name -> (Open-Meteo hourly variable, range)
HOURLY = {
    "wave_height": ("wave_height", 0, 35), "wave_period": ("wave_period", 0, 40),
    "wave_direction": ("wave_direction", 0, 360), "wave_peak_period": ("wave_peak_period", 0, 40),
    "swell_height": ("swell_wave_height", 0, 35), "swell_period": ("swell_wave_period", 0, 40),
    "swell_direction": ("swell_wave_direction", 0, 360), "swell_peak_period": ("swell_wave_peak_period", 0, 40),
    "swell2_height": ("secondary_swell_wave_height", 0, 35), "swell2_period": ("secondary_swell_wave_period", 0, 40),
    "swell2_direction": ("secondary_swell_wave_direction", 0, 360),
    "wind_wave_height": ("wind_wave_height", 0, 35), "wind_wave_period": ("wind_wave_period", 0, 40),
    "wind_wave_direction": ("wind_wave_direction", 0, 360), "water_temp": ("sea_surface_temperature", -5, 45),
}
DAILY = {"wave_height": ("wave_height_max", 0, 35), "direction": ("wave_direction_dominant", 0, 360),
         "period": ("wave_period_max", 0, 40),
         "swell_height": ("swell_wave_height_max", 0, 35), "swell_direction": ("swell_wave_direction_dominant", 0, 360),
         "swell_period": ("swell_wave_period_max", 0, 40)}
SERIES = ("wave_height", "wave_period", "wave_direction", "swell_height", "swell_period", "swell_direction",
          "water_temp")                                          # the columns of the ``hourly`` fact
WIND_FACTORS = {"kn": (1.943844, "kn"), "kmh": (3.6, "km/h"), "mph": (2.236936, "mph"), "ms": (1.0, "m/s")}


def _value(v: Any, low: float, high: float) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high:
        return None
    return round(float(v), 2)


def _column(block: Mapping[str, Any], name: str, n: int, low: float, high: float) -> list[float | None]:
    col = block.get(name)
    col = col if isinstance(col, list) else []
    return [_value(col[i], low, high) if i < len(col) else None for i in range(n)]


def _height_unit(cfg: Mapping[str, Any]) -> str:
    return str(cfg.get("height_unit") or ("ft" if cfg.get("units") == "imperial" else "m"))


def _height(metres: float | None, unit: str) -> float | None:
    return None if metres is None else metres * (td.FEET if unit == "ft" else 1.0)


class MarinePlugin(Plugin):
    api = 1
    name = "marine"
    title = "Marine (waves and swell)"
    category = "weather"
    summary = "Waves, swell and water temperature (Open-Meteo, NDBC buoys), optional US coastal alerts."
    keywords = ("marine", "waves", "wave", "swell", "surf", "buoy", "ndbc", "sea temperature", "water temperature",
                "coastal", "rip current", "open-meteo", "nws")
    default_interval = 900.0
    secrets = {"location": "The place as 'lat,lon' or a grid square (locator, such as JJ00aa); required. For a beach, a "
                           "point a little offshore gives better model values. Write-only, sent only to Open-Meteo and, "
                           "with alerts: nws, to NWS",
               "api_key": "An Open-Meteo customer API key (needed for commercial use)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "maxLength": 40, "title": "Place name",
                     "description": "Empty: Marine (never the coordinates)", "x-ttywall": {"order": 1}},
            "units": {"enum": ["metric", "imperial"], "default": "metric", "title": "Units",
                      "description": "metric: metres and C. imperial: feet and F", "x-ttywall": {"order": 2}},
            "height_unit": {"enum": ["m", "ft"], "title": "Wave height unit",
                            "description": "Empty: m (metric) or ft (imperial)", "x-ttywall": {"order": 3}},
            "wind_unit": {"enum": list(WIND_FACTORS), "default": "kn", "title": "Wind speed unit",
                          "description": "For the buoy's wind", "x-ttywall": {"order": 4}},
            "beach_facing": {"type": "integer", "minimum": 0, "maximum": 359, "title": "Beach looks out to",
                             "description": "Compass degrees looking from the beach out to sea (90: east). Empty: no "
                                            "onshore, offshore or left and right wording", "x-ttywall": {"order": 5}},
            "buoy": {"type": "string", "pattern": "^[A-Za-z0-9]{3,8}$", "title": "NDBC buoy",
                     "description": "Station id from ndbc.noaa.gov; its fresh values replace the model's",
                     "x-ttywall": {"order": 6}},
            "alerts": {"enum": ["none", "nws"], "default": "none", "title": "Coastal alerts",
                       "description": "nws: US National Weather Service coastal alerts for the place, each one an item",
                       "x-ttywall": {"order": 7}},
            "alert_severity": wa.severity_option("What each NWS alert severity means here; ok hides that alert", 8),
            "wave_warn": {"type": "number", "minimum": 0, "title": "Warn: wave height",
                          "description": "Problem for waves at or above this, in the wave height unit. Unset: off",
                          "x-ttywall": {"order": 9, "advanced": True}},
            "wave_crit": {"type": "number", "minimum": 0, "title": "Critical: wave height",
                          "description": "As above. Unset: off", "x-ttywall": {"order": 10, "advanced": True}},
            "timezone": {"type": "string", "default": "auto", "maxLength": 64, "title": "Time zone",
                         "description": "IANA name such as America/Halifax, or auto (the place's)",
                         "x-ttywall": {"order": 11}},
            "hour_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Hours",
                            "description": "inherit: 24h", "x-ttywall": {"order": 12}},
            "hours": {"type": "integer", "minimum": 1, "maximum": 48, "default": 48, "title": "Forecast hours",
                      "x-ttywall": {"order": 13, "advanced": True}},
            "days": {"type": "integer", "minimum": 1, "maximum": 7, "default": 7, "title": "Forecast days",
                     "x-ttywall": {"order": 14, "advanced": True}},
            "url": {"type": "string", "format": "uri", "title": "Open-Meteo URL",
                    "description": "Only for your own Open-Meteo server or a test server",
                    "x-ttywall": {"order": 15, "advanced": True}},
            "buoy_url": {"type": "string", "format": "uri", "default": DEFAULT_BUOY_URL, "title": "NDBC URL",
                         "x-ttywall": {"order": 16, "advanced": True}},
            "nws_url": {"type": "string", "format": "uri", "default": wa.DEFAULT_NWS_URL, "title": "NWS URL",
                        "x-ttywall": {"order": 17, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._forecast: tuple[float, dict[str, Any]] | None = None   # (fetched at, parsed answer)

    # ---- requests ---------------------------------------------------------------------------------------------

    def _place(self, ctx: Context) -> tuple[float, float]:
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("the location secret is not set (lat,lon in decimal degrees, or a grid square)")
        return parse_location(loc)

    async def _get(self, ctx: Context, what: str, url: str, params: Mapping[str, str] | None = None,
                   accept: str = "application/json") -> tuple[int, bytes]:
        with private_url(what):  # the query may be the place
            async with ctx.http().get(url, params=params or {},
                                      headers={"User-Agent": USER_AGENT, "Accept": accept}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"{what} rejected the request (HTTP {r.status})")
                return r.status, await read_capped(r, MAX_BYTES, f"the {what} answer")

    async def _model(self, ctx: Context, lat: float, lon: float) -> dict[str, Any]:
        cfg = ctx.config
        key = ctx.secret("api_key")
        host, extra = om.endpoint("marine", key)
        days = max(int(cfg.get("days") or 7), 3)      # 48 hours ahead reach into the third day
        params = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "timeformat": "unixtime",
                  "timezone": str(cfg.get("timezone") or "auto"), "forecast_days": str(days),
                  "hourly": ",".join(v[0] for v in HOURLY.values()),
                  "daily": ",".join(v[0] for v in DAILY.values()), **extra}
        status, raw = await self._get(ctx, "Open-Meteo", f"{str(cfg.get('url') or host).rstrip('/')}/v1/marine", params)
        if status == 400 and b"API key" in raw:
            raise AuthError("Open-Meteo rejected the API key")
        if status == 400 and b"No data is available" in raw:       # far inland
            return {"tz": "UTC", "times": [], "columns": {}, "daily": []}
        if status != 200:
            raise ConnectionError(f"Open-Meteo answered HTTP {status}")
        try:
            body = json.loads(raw)
            block, days_block = body["hourly"], body["daily"]
            times = [float(t) for t in block["time"]][:400]
            columns = {k: _column(block, v, len(times), lo, hi) for k, (v, lo, hi) in HOURLY.items()}
            dtimes = [float(t) for t in days_block["time"]][:16]
            dcols = {k: _column(days_block, v, len(dtimes), lo, hi) for k, (v, lo, hi) in DAILY.items()}
            found = str(cfg.get("timezone") or "auto")
            if found == "auto":
                found = td.clean_name(body.get("timezone"), 64) or "UTC"
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError) as e:
            raise ValueError(f"unexpected answer from Open-Meteo ({type(e).__name__})") from None
        if str(td.zone(found)) != found and str(cfg.get("timezone") or "auto") != "auto":
            raise ValueError("unknown timezone")
        daily = [{"date": td.local_date(t + 43200, found).isoformat(), **{k: dcols[k][i] for k in DAILY}}
                 for i, t in enumerate(dtimes)]
        return {"tz": found, "times": times, "columns": columns, "daily": daily}

    async def _buoy(self, ctx: Context) -> tuple[dict[str, Any], str]:
        """The buoy's fresh values (``ndbc.reading``) and, when it cannot be read, why."""
        station = str(ctx.config.get("buoy") or "").upper()
        base = f"{str(ctx.config.get('buoy_url') or DEFAULT_BUOY_URL).rstrip('/')}/data/realtime2/{station}"
        rows: dict[str, tuple[float, float]] = {}
        try:
            for suffix in ("txt", "spec"):
                status, raw = await self._get(ctx, "NDBC", f"{base}.{suffix}", accept="text/plain")
                if status == 404 and suffix == "spec":     # a buoy without a wave spectrum
                    continue
                if status == 404:
                    return {}, f"NDBC has no buoy {station}"
                if status != 200:
                    raise ConnectionError(f"NDBC answered HTTP {status}")
                for name, got in ndbc.parse(raw.decode("ascii", "replace"), self._now()).items():
                    if name not in rows or got[1] > rows[name][1]:       # both files have some: the newer, else .txt
                        rows[name] = got
        except (ConnectionError, AuthError) as e:
            return {}, str(e)
        except (aiohttp.ClientError, TimeoutError):
            return {}, "NDBC could not be reached"
        except ValueError:
            return {}, f"no readable data for buoy {station}"
        return ndbc.reading(rows), ""

    async def _alerts(self, ctx: Context, lat: float, lon: float) -> tuple[list[Item], str]:
        sev = {**wa.ALERT_DEFAULTS, **(ctx.config.get("alert_severity") or {})}
        base = str(ctx.config.get("nws_url") or wa.DEFAULT_NWS_URL).rstrip("/")
        try:
            status, raw = await self._get(ctx, "NWS", f"{base}/alerts/active", {"point": f"{lat:.4f},{lon:.4f}"},
                                          "application/geo+json")
            if status != 200:
                raise ConnectionError(f"NWS answered HTTP {status}")
            return wa.nws_items(json.loads(raw), sev, only=COASTAL_EVENTS), ""
        except (ConnectionError, AuthError) as e:
            return [], str(e)
        except (aiohttp.ClientError, TimeoutError):
            return [], "NWS could not be reached"
        except (KeyError, TypeError, AttributeError, ValueError):
            return [], "NWS answered something unexpected"

    # ---- publishing -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        lat, lon = self._place(ctx)
        now = self._now()
        if self._forecast is None or now - self._forecast[0] >= FORECAST_EVERY - 60:
            self._forecast = (now, await self._model(ctx, lat, lon))
        fetched, model = self._forecast
        items: list[Item] = []
        facts = self._facts(ctx.config, model, now)
        facts["updated"] = int(fetched)
        if ctx.config.get("buoy"):
            reading, error = await self._buoy(ctx)
            self._observed(facts, ctx.config, reading, now)
            if error:
                items.append(Item("buoy", f"Buoy {facts['buoy_name']}", Severity.UNKNOWN, error,
                                  labels={"kind": "buoy"}))
        if facts.get("wave_height") is None and facts.get("water_temp") is None and \
                not any(v is not None for v in facts["hourly"]["wave_height"]):
            facts["no_data"] = True
        items += self._waves(ctx.config, facts)
        if ctx.config.get("alerts") == "nws":
            alerts, error = await self._alerts(ctx, lat, lon)
            items += alerts
            facts["alerts"] = len(alerts)
            if error:
                items.append(Item("alerts", "Coastal alerts", Severity.UNKNOWN, error, labels={"kind": "alerts"}))
        self._credit(ctx.config, facts)
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _facts(cfg: Mapping[str, Any], model: Mapping[str, Any], now: float) -> dict[str, Any]:
        times, columns, tz = model["times"], model["columns"], model["tz"]
        # the row of the current hour; an answer that ends before now gives nothing
        at = next((i for i, t in enumerate(times) if t > now - 3600), len(times))
        hours = slice(at, at + int(cfg.get("hours") or 48))
        facts: dict[str, Any] = {
            "place": str(cfg.get("name") or "").strip() or "Marine", "tz": tz,
            "hour_format": "12h" if cfg.get("hour_format") == "12h" else "24h",
            "height_unit": _height_unit(cfg), "temp_unit": "F" if cfg.get("units") == "imperial" else "C",
            "wind_unit": str(cfg.get("wind_unit") or "kn"),
            "hourly": {"time": [int(t) for t in times[hours]],
                       **{k: columns[k][hours] for k in SERIES if k in columns}},
        }
        for k in SERIES:
            facts["hourly"].setdefault(k, [])
        for k in HOURLY:
            if at < len(times) and columns[k][at] is not None:
                facts[k] = columns[k][at]
        if "water_temp" in facts:
            facts["water_temp_from"] = "model"
        today = td.local_date(now, tz).isoformat()
        days = [d for d in model["daily"] if d["date"] >= today][: int(cfg.get("days") or 7)]
        daily: dict[str, list[Any]] = {"date": [d["date"] for d in days],
                                       **{k: [d[k] for d in days] for k in DAILY}, "water_temp": []}
        for d in days:        # Open-Meteo has no daily water temperature: the day's mean
            got = [v for t, v in zip(times, columns.get("water_temp", []))
                   if v is not None and td.local_date(t, tz).isoformat() == d["date"]]
            daily["water_temp"].append(round(sum(got) / len(got), 1) if got else None)
        facts["daily"] = daily
        if cfg.get("beach_facing") is not None:
            facts["beach_facing"] = int(cfg["beach_facing"])
        return facts

    @staticmethod
    def _observed(facts: dict[str, Any], cfg: Mapping[str, Any], reading: Mapping[str, Any], now: float) -> None:
        """The buoy's fresh values over the model's, a group at a time (never a buoy height with a model period)."""
        facts["buoy_name"] = str(cfg.get("buoy") or "").upper()
        for group, prefix in (("wave", "wave"), ("swell", "swell"), ("wind_wave", "wind_wave")):
            got = reading.get(group)
            if not got:
                continue
            for part, name in (("value", "height"), ("period", "period"), ("direction", "direction")):
                facts.pop(f"{prefix}_{name}", None)
                if got[part] is not None:
                    facts[f"{prefix}_{name}"] = got[part]
            facts.pop(f"{prefix}_peak_period", None)
            facts[f"{prefix}_from"] = "buoy"
        if "water" in reading:
            facts.update(water_temp=reading["water"]["value"], water_temp_from="buoy")
        wind = reading.get("wind")
        if wind:
            for part, name in (("value", "buoy_wind"), ("direction", "buoy_wind_direction"), ("gust", "buoy_wind_gust")):
                if wind[part] is not None:
                    facts[name] = wind[part]
        if "time" in reading:
            facts.update(buoy_time=int(reading["time"]), buoy_obs_age=max(0, int(now - reading["time"])))

    @staticmethod
    def _waves(cfg: Mapping[str, Any], facts: Mapping[str, Any]) -> list[Item]:
        warn, crit = cfg.get("wave_warn"), cfg.get("wave_crit")
        if warn is None and crit is None:
            return []
        unit = facts["height_unit"]
        value = _height(facts.get("wave_height"), unit)
        title = f"Waves {facts['place']}"
        if value is None:
            return [Item("waves", title, Severity.UNKNOWN, "no wave height", labels={"kind": "waves"})]
        value = round(value, 1)       # judge what is shown
        sev = Severity.CRIT if crit is not None and value >= crit else \
            Severity.WARN if warn is not None and value >= warn else Severity.OK
        detail = f"{value:.1f} {unit} ({'buoy' if facts.get('wave_from') == 'buoy' else 'model'})"
        return [Item("waves", title, sev, detail, labels={"kind": "waves"})]

    @staticmethod
    def _credit(cfg: Mapping[str, Any], facts: dict[str, Any]) -> None:
        names = ["Open-Meteo.com (CC BY 4.0)"]
        if cfg.get("buoy"):
            names.append("NOAA NDBC")
        if cfg.get("alerts") == "nws":
            names.append("NWS")
        facts.update(credit=", ".join(names), licence="CC BY 4.0", credit_required=True,
                     attribution="Waves: Open-Meteo.com (CC BY 4.0)"
                                 + (". Buoy: NOAA NDBC" if cfg.get("buoy") else "")
                                 + (". Alerts: National Weather Service" if cfg.get("alerts") == "nws" else ""))

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        f = snap.facts
        if f.get("no_data"):
            return f"connected; {NO_DATA}"
        text = f"connected; {f['place']}: waves {_length(f.get('wave_height'), f['height_unit'])}"
        for key in ("buoy", "alerts"):
            item = next((i for i in snap.items if i.key == key), None)
            if item:
                text += f"; {key}: {item.detail}"
        return text


# ---- widgets ---------------------------------------------------------------------------------------------------


def _length(metres: Any, unit: str) -> str:
    v = _height(metres, unit)
    return "-" if v is None else f"{v:.1f} {unit}"


def _seconds(v: Any) -> str:
    return "-" if v is None else f"{v:.0f} s"


def _degrees(v: Any) -> str:
    return "" if v is None else f"{compass(v)} ({v:.0f})"


def _temp(c: Any, unit: str) -> str:
    return "-" if c is None else f"{c * 9 / 5 + 32 if unit == 'F' else c:.0f} {unit}"


def _arrow(direction: Any, canvas: Canvas) -> str:
    """Where the swell is heading (``direction`` is where it comes from), in four arrows or ASCII."""
    if direction is None:
        return " "
    at = int(((direction + 180.0) % 360.0 + 45.0) // 90.0) % 4       # heading N, E, S, W
    return ("\u2191\u2192\u2193\u2190" if canvas.glyphs.arrows else "^>v<")[at]


def _schema() -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "properties": {
        "hour_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Hours"}}}


class _Widget:
    """Header, the "no data" answer and the last row (required credit left to the frame) the marine widgets share."""

    options_schema = _schema()
    needs = "hourly"

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.hour_format = str((options or {}).get("hour_format", "inherit"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "height_unit" not in f:
            notice(canvas, view, "no data")
        elif f.get("no_data"):
            notice(canvas, view, NO_DATA)
        else:
            self.draw(view, canvas)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        raise NotImplementedError

    def time(self, view: SourceView, t: float, short: bool = False) -> str:
        fmt = self.hour_format if self.hour_format != "inherit" else str(view.facts.get("hour_format", "24h"))
        return clock(datetime.fromtimestamp(t, td.zone(str(view.facts.get("tz")))), fmt, short)

    @staticmethod
    def header(view: SourceView, canvas: Canvas, title: str, right: str = "") -> None:
        if view.status.state.value != "fresh" and view.age is not None:
            right = f"data {fmt_age(view.age)} old"
        room = canvas.w - (len(right) + 1 if right else 0)
        canvas.text_ellipsis(0, 0, title, room, C_WHITE, bold=True)
        if right:
            canvas.text_ellipsis(max(0, canvas.w - len(right)), 0, right, canvas.w, C_DIM)

    @staticmethod
    def rows(canvas: Canvas) -> int:
        return canvas.h - 1          # the last row is the frame's credit line

    def footer(self, canvas: Canvas, used: int) -> None:
        y = self.rows(canvas) - 1
        if y >= used:
            canvas.text_ellipsis(0, y, NOTE, canvas.w, C_DIM)


class NowWidget(_Widget):
    """The wave height in big digits; swell, second swell, wind wave, water temperature, where it comes from."""

    size_hints = SizeHints((40, 8), (44, 12), (100, 20), "both")

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        unit, facing = f["height_unit"], f.get("beach_facing")
        if f.get("wave_from") == "buoy" or f.get("water_temp_from") == "buoy" or f.get("swell_from") == "buoy":
            source = f"buoy {fmt_age(view.now - f.get('buoy_time', view.now))} ago"
        else:
            source = "model"
        self.header(view, canvas, str(f["place"]), source)
        lines: list[tuple[str, int]] = []
        swell = f"swell {_length(f.get('swell_height'), unit)} {_seconds(f.get('swell_period'))}"
        if f.get("swell_direction") is not None:
            swell += f" from {_degrees(f['swell_direction'])}"
        lines.append((swell, C_CYAN))
        water = f"water {_temp(f.get('water_temp'), f['temp_unit'])}"
        lines.append((water, C_WHITE))
        angle = sh.swell_angle(f.get("swell_direction"), facing)
        if angle:
            lines.append((f"swell comes {angle}", C_GREY))
        if f.get("swell2_height"):
            lines.append((f"2nd swell {_length(f['swell2_height'], unit)} {_seconds(f.get('swell2_period'))} "
                          f"{_degrees(f.get('swell2_direction'))}".rstrip(), C_GREY))
        if f.get("wind_wave_height") is not None:
            lines.append((f"wind wave {_length(f['wind_wave_height'], unit)} {_seconds(f.get('wind_wave_period'))} "
                          f"{_degrees(f.get('wind_wave_direction'))}".rstrip(), C_GREY))
        if f.get("buoy_wind") is not None:
            factor, speed = WIND_FACTORS.get(f["wind_unit"], WIND_FACTORS["kn"])
            text = f"buoy wind {f['buoy_wind'] * factor:.0f} {speed} {_degrees(f.get('buoy_wind_direction'))}".rstrip()
            word = sh.shore(f.get("buoy_wind_direction"), facing)
            lines.append((f"{text}, {word}" if word else text, C_GREY))
        n = f.get("alerts")
        if n:
            worst = max((i.severity for i in view.items if i.labels.get("kind") == "alert"), default=Severity.INFO)
            lines.insert(0, (f"{n} coastal alert{'s' if n != 1 else ''}",
                             C_RED if worst >= Severity.CRIT else C_YELLOW))

        height = _height(f.get("wave_height"), unit)
        detail = f"{_seconds(f.get('wave_period'))} {_degrees(f.get('wave_direction'))}".rstrip()
        room = self.rows(canvas)
        drawn = None
        if height is not None and room >= 6:
            beside = canvas.w >= 56
            drawn = draw_big(canvas, 0, 1, f"{height:.1f}", C_CYAN, canvas.w // 3 if beside else canvas.w - 14,
                             min(room - 1, max(9, room // 3)) if beside else min(room - 3, max(4, room // 3)),
                             max_scale=8)
        if drawn:
            bw, bh = drawn
            canvas.text_ellipsis(bw + 2, 1, unit, canvas.w - bw - 2, C_CYAN, bold=True)
            if bh > 1:
                canvas.text_ellipsis(bw + 2, 2, detail, canvas.w - bw - 2, C_WHITE)
            if canvas.w >= 56:
                x, y = max(bw + 2 + len(detail), canvas.w // 3 + 2) + 2, 1
            else:
                x, y = 0, 1 + max(bh, 2)
                if bh > 2:      # a small box: the water temperature beside the digits, the rows below are few
                    canvas.text_ellipsis(bw + 2, 3, water, canvas.w - bw - 2, C_WHITE)
                    lines.remove((water, C_WHITE))
        else:
            canvas.text_ellipsis(0, 1, f"waves {_length(f.get('wave_height'), unit)} {detail}", canvas.w, C_WHITE,
                                 bold=True)
            x, y = 0, 2
        for text, colour in lines:
            if y >= room:
                break
            canvas.text_ellipsis(x, y, text, canvas.w - x, colour)
            y += 1
        self.footer(canvas, max(y, 1 + (drawn[1] if drawn else 0)))


class SwellWidget(_Widget):
    """The next 48 hours of swell as columns (hour, height, period, direction), with a sparkline of the height."""

    size_hints = SizeHints((40, 8), (72, 9), (100, 14), "both")

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        unit, hourly = f["height_unit"], f["hourly"]
        times = [(i, t) for i, t in enumerate(hourly["time"]) if t > view.now - 3600]
        key = "swell" if any(v is not None for v in hourly["swell_height"]) else "wave"
        self.header(view, canvas, f"{f['place']}  {'swell' if key == 'swell' else 'waves'} ({unit}), "
                                  f"next {len(times)} h")
        if not times or not any(v is not None for v in hourly[f"{key}_height"]):
            canvas.text_ellipsis(0, 1, "no forecast hours", canvas.w, C_GREY)
            return
        width = 7 if f.get("hour_format") == "12h" or self.hour_format == "12h" else 6
        fit = max(1, canvas.w // width)
        step = next((s for s in (1, 2, 3, 4, 6, 8, 12) if s * fit >= len(times)), 12)
        room = self.rows(canvas)
        for col, (i, t) in enumerate(times[::step][:fit]):
            x = col * width
            direction = hourly[f"{key}_direction"][i]
            height = _height(hourly[f"{key}_height"][i], unit)
            period = hourly[f"{key}_period"][i]
            cells = ((self.time(view, t, short=True), C_DIM), ("-" if height is None else f"{height:.1f}", C_CYAN),
                     ("-" if period is None else f"{period:.0f}s", C_WHITE),
                     (f"{_arrow(direction, canvas)}{compass(direction)}", C_GREY))
            for y, (text, colour) in enumerate(cells, 1):
                if y < room:
                    canvas.text_ellipsis(x, y, text, width - 1, colour)
        y = 5
        if y < room:      # under the columns: ``width`` cells for every ``step`` hours, so all hours fit any width
            heights = [_height(hourly[f"{key}_height"][i], unit) for i, _ in times]
            cells_wide = min(canvas.w, len(times) * width // step)
            values = [v for v in (heights[x * step // width] for x in range(cells_wide)) if v is not None]
            spark(canvas, 0, y, len(values), values, V_SPARK, unit=unit, min_points=3)
            y += 1
        self.footer(canvas, y)


class OutlookWidget(_Widget):
    """A week, one column a day: highest waves, longest period, main direction, water temperature."""

    size_hints = SizeHints((40, 8), (56, 8), (84, 10), "both")

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        unit, daily = f["height_unit"], f["daily"]
        self.header(view, canvas, f"{f['place']}  outlook ({unit})")
        n = len(daily["date"])
        if not n:
            canvas.text_ellipsis(0, 1, "no forecast days", canvas.w, C_GREY)
            return
        width = max(5, min(12, canvas.w // n))
        room = self.rows(canvas)
        for col, day in enumerate(daily["date"][: max(1, canvas.w // width)]):
            x = col * width
            date = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
            height = _height(daily["wave_height"][col], unit)
            period = daily["period"][col]
            direction = daily["direction"][col]
            temp = daily["water_temp"][col]
            cells = [(WEEKDAYS[date.weekday()], C_DIM), ("-" if height is None else f"{height:.1f}", C_CYAN),
                     ("-" if period is None else f"{period:.0f}s", C_WHITE), (compass(direction) or "-", C_GREY),
                     ("-" if temp is None else _temp(temp, f["temp_unit"]).replace(" ", ""), C_GREY)]
            for y, (text, colour) in enumerate(cells, 1):
                if y < room:
                    canvas.text_ellipsis(x, y, text, width - 1, colour)
        self.footer(canvas, 6)


MarinePlugin.widgets = {"now": NowWidget, "swell": SwellWidget, "outlook": OutlookWidget, "problems": ProblemsWidget}
