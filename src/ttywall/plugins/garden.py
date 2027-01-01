"""garden plugin: the weather as a grower reads it (docs/plugins/garden.md, #817): frost tonight, soil temperature and
moisture at depth, rain against evapotranspiration, dry and calm hours and growing degree days.

Read-only: ``GET <url>/v1/forecast`` of Open-Meteo per poll, and for the growing degree days ``GET .../v1/archive``
twice a day at most (this season and last). Nothing else is requested. Values of your own soil probes are read from the
facts of other sources (``sensors``), never from a device.

The place is private: it is the write-only secret ``location``, sent only to Open-Meteo and never put in facts, items,
logs or error texts.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping

import ttywall.plugins._garden as G
import ttywall.plugins._openmeteo as om
from ttywall.plugin_api import (AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView,
                                TermProfile)
from ttywall.plugins._common import (C_BLUE, C_CYAN, C_DIM, C_GREY, C_WHITE, C_YELLOW, PROJECT_USER_AGENT,
                                     ProblemsWidget, notice, parse_location, private_url, zone as zoneinfo)

DEFAULT_URL = "https://api.open-meteo.com"
ARCHIVE_URL = "https://archive-api.open-meteo.com"
REPUBLISH = 60.0               # how often the hour, the night and your own probes are looked at between requests
SEVERITIES = ("off", "info", "warn")
MAX_SENSORS = 8
ARCHIVE_EVERY = 43200.0        # the past does not change; its last days arrive late
ARCHIVE_PAST = 7               # days before today the forecast answer must cover: the archive lags by about 5
CONFIG_DEFAULTS = {"frost_below": 0.0, "ground_frost_below": 0.0, "gdd_base": 5.0, "gdd_cap": 30.0,
                   "gdd_start": "03-01", "water_balance_days": 7, "max_wind": 10.0, "max_rain": 0.0, "dry_after": 3}


def option(config: Mapping[str, Any], name: str) -> Any:
    v = config.get(name)
    return CONFIG_DEFAULTS.get(name) if v is None or v == "" else v


def fmt(v: float | None, digits: int = 0) -> str:
    if v is None:
        return "-"
    s = f"{v:.{digits}f}"
    return s[1:] if s.startswith("-") and not float(s) else s


def water_words(balance: float | None) -> str:
    """``17 mm short``, ``4 mm over``: the balance as numbers, without advice."""
    if balance is None:
        return "not known"
    n = fmt(abs(balance))
    return "even" if n == "0" else f"{n} mm {'short' if balance < 0 else 'over'}"


class GardenPlugin(Plugin):
    api = 1
    name = "garden"
    title = "Field and garden"
    category = "weather"
    page_scenes = ("garden",)
    summary = "Frost tonight, soil temperature and moisture, water balance, dry hours and growing degree days."
    keywords = ("garden", "allotment", "farm", "vineyard", "soil", "frost", "evapotranspiration", "growing degree days",
                "irrigation", "spraying", "open-meteo")
    default_interval = 1800.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "maxLength": 40, "title": "Place name",
                     "description": "Shown on the page. Empty: none (never the coordinates)",
                     "x-ttywall": {"order": 1}},
            "timezone": {"type": "string", "default": "auto", "maxLength": 64, "title": "Time zone",
                         "description": "IANA name such as Europe/Paris, or auto (the place's own zone)",
                         "x-ttywall": {"order": 2}},
            "frost_below": {"type": "number", "minimum": -20, "maximum": 10, "default": 0,
                            "title": "Frost at or below",
                            "description": "Air temperature (2 m) tonight, in °C, from which the page says frost",
                            "x-ttywall": {"order": 3, "unit": "°C"}},
            "ground_frost_below": {"type": "number", "minimum": -20, "maximum": 10, "default": 0,
                                   "title": "Ground frost at or below", "description": "The same at the ground, in °C",
                                   "x-ttywall": {"order": 4, "unit": "°C"}},
            "frost_severity": {"type": "string", "enum": list(SEVERITIES), "default": "off",
                               "title": "Frost tonight as a problem",
                               "description": "off: the page says it, nothing else. info or warn: an item (warn is a "
                                              "problem)", "x-ttywall": {"order": 5}},
            "water_balance_days": {"type": "integer", "minimum": 2, "maximum": 14, "default": 7,
                                   "title": "Water balance over", "x-ttywall": {"order": 6, "unit": "days"}},
            "water_deficit": {"type": "number", "minimum": 0, "maximum": 500, "title": "Your deficit mark",
                              "description": "Millimetres short from which the balance is pointed out. Empty: no mark",
                              "x-ttywall": {"order": 7, "unit": "mm"}},
            "dry_below": {"type": "number", "minimum": 0, "maximum": 100, "title": "Soil is dry below",
                          "description": "Percent water by volume; depends on your soil. Empty: no word",
                          "x-ttywall": {"order": 8, "unit": "%"}},
            "wet_above": {"type": "number", "minimum": 0, "maximum": 100, "title": "Soil is wet above",
                          "x-ttywall": {"order": 9, "unit": "%"}},
            "max_wind": {"type": "number", "minimum": 0, "maximum": 100, "default": 10,
                         "title": "Calm: wind up to", "x-ttywall": {"order": 10, "unit": "km/h"}},
            "max_rain": {"type": "number", "minimum": 0, "maximum": 10, "default": 0, "title": "Dry: rain up to",
                         "description": "Millimetres in an hour that still count as dry",
                         "x-ttywall": {"order": 11, "unit": "mm"}},
            "dry_after": {"type": "integer", "minimum": 0, "maximum": 12, "default": 3,
                          "title": "Calm hours: then dry for",
                          "description": "Hours after a dry and calm hour that must stay dry",
                          "x-ttywall": {"order": 12, "unit": "hours"}},
            "gdd_start": {"type": "string", "default": "03-01", "pattern": "^[01][0-9]-[0-3][0-9]$",
                          "title": "Degree days start on", "description": "Month and day of every year, MM-DD",
                          "x-ttywall": {"order": 13}},
            "gdd_base": {"type": "number", "minimum": -10, "maximum": 30, "default": 5, "title": "Base temperature",
                         "x-ttywall": {"order": 14, "unit": "°C"}},
            "gdd_cap": {"type": "number", "minimum": 0, "maximum": 50, "default": 30, "title": "Upper temperature",
                        "description": "Warmer than this counts as this", "x-ttywall": {"order": 15, "unit": "°C"}},
            "gdd_marks": {
                "type": "array", "maxItems": 6, "title": "Your degree day marks",
                "description": "Lines on the degree day curve, such as the sum at which a crop flowers",
                "items": {"type": "object", "additionalProperties": False, "required": ["at", "name"], "properties": {
                    "at": {"type": "number", "minimum": 1, "maximum": 10000, "title": "Degree days"},
                    "name": {"type": "string", "maxLength": 20, "title": "Name"}}},
                "x-ttywall": {"order": 16}},
            "sensors": {
                "type": "array", "maxItems": MAX_SENSORS, "title": "Your own soil probes",
                "description": "A fact of another source replaces the model's value of one layer while that source "
                               "is fresh. Temperatures in °C (°F is converted when the source states it), moisture "
                               "in percent",
                "items": {"type": "object", "additionalProperties": False,
                          "required": ["layer", "value", "source", "fact"], "properties": {
                              "layer": {"type": "string", "enum": list(G.LAYER_NAMES), "title": "Layer (cm)"},
                              "value": {"type": "string", "enum": ["temperature", "moisture"], "title": "Value"},
                              "source": {"type": "string", "minLength": 1, "maxLength": 64, "title": "Source"},
                              "fact": {"type": "string", "minLength": 1, "maxLength": 200, "title": "Fact"}}},
                "x-ttywall": {"order": 17}},
            "url": {"type": "string", "format": "uri", "title": "Open-Meteo URL",
                    "description": "Only for your own Open-Meteo server (forecast and archive)",
                    "x-ttywall": {"order": 18, "advanced": True}},
        },
    }

    secrets = {"location": "The place as 'lat,lon' in decimal degrees, e.g. 48.8584,2.2945, or a grid square (required; "
                           "write-only, sent only to Open-Meteo)",
               "api_key": "An Open-Meteo customer API key (needed for commercial use); requests then go to the "
                          "customer hosts"}

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._past: tuple[tuple[Any, ...], float, dict[date, tuple[float, float]]] | None = None

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        start = str(option(options, "gdd_start"))
        try:
            G.season_start(date(2001, 1, 1), start)        # a year without 29 February
        except ValueError:
            return ["gdd_start"], "a month and day of every year, MM-DD"
        if not float(option(options, "gdd_cap")) > float(option(options, "gdd_base")):
            return ["gdd_cap"], "the upper temperature is above the base temperature"
        dry, wet = options.get("dry_below"), options.get("wet_above")
        if dry is not None and wet is not None and not float(wet) >= float(dry):
            return ["wet_above"], "wet is not below dry"
        seen = set()
        for i, row in enumerate(options.get("sensors") or []):
            key = (row.get("layer"), row.get("value"))
            if key in seen:
                return ["sensors", i, "value"], "this layer has a probe for this value already"
            seen.add(key)
        return None

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, url: str, params: Mapping[str, str]) -> Any:
        with private_url("Open-Meteo"):  # the query is the place
            async with ctx.http().get(url, params=params, headers={"User-Agent": PROJECT_USER_AGENT,
                                                                   "Accept": "application/json"}) as r:
                if r.status == 400 and "apikey" in params and b"API key" in await r.read():
                    raise AuthError("Open-Meteo rejected the API key")
                if r.status != 200:      # the reason can quote the request, and with it the place: not repeated
                    raise ConnectionError(f"Open-Meteo answered HTTP {r.status}")
                try:
                    return await r.json(content_type=None)
                except ValueError:
                    raise ValueError("Open-Meteo answered non-JSON") from None

    def _endpoint(self, ctx: Context, kind: str) -> tuple[str, dict[str, str]]:
        """``(base URL, extra parameters)``: with ``api_key`` the customer host, unless ``url`` names another
        server."""
        host, extra = om.endpoint(kind, ctx.secret("api_key"))
        own = str(ctx.config.get("url") or "").rstrip("/")
        return (own if own and own != DEFAULT_URL else host), extra

    def _place(self, ctx: Context) -> dict[str, str]:
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("the location secret is not set (lat,lon in decimal degrees, or a grid square)")
        lat, lon = parse_location(loc)
        return {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}",
                "timezone": str(ctx.config.get("timezone") or "auto")}

    async def fetch(self, ctx: Context) -> dict[str, Any]:
        """The forecast (with the last days) and, when a season runs, the archived temperatures."""
        place = self._place(ctx)
        base, extra = self._endpoint(ctx, "forecast")
        params = {**place, "current": "temperature_2m", "hourly": ",".join(G.HOURLY), "daily": ",".join(G.DAILY),
                  "past_days": str(max(int(option(ctx.config, "water_balance_days")) - 1, ARCHIVE_PAST)),
                  "forecast_days": "4", "timeformat": "unixtime", "temperature_unit": "celsius",
                  "wind_speed_unit": "kmh", "precipitation_unit": "mm", **extra}
        body = await self._get(ctx, f"{base}/v1/forecast", params)
        try:
            data = G.parse_forecast(body)
            current = G.num((body.get("current") or {}).get("temperature_2m"))
        except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError, OSError) as e:
            raise ValueError(f"unexpected answer from Open-Meteo ({type(e).__name__})") from None
        data["air"] = current
        data["read"] = self._now()
        data["past"], data["past_error"] = await self._history(ctx, place, data)
        return data

    async def _history(self, ctx: Context, place: Mapping[str, str],
                       data: Mapping[str, Any]) -> tuple[dict[date, tuple[float, float]], str]:
        """Daily temperatures of this season and of last year's, from the archive. Kept for half a day: a failure is
        said in the degree days, the rest of the source still works."""
        today = datetime.fromtimestamp(self._now(), G.zone(data["tz"])).date()
        start = G.season_start(today, str(option(ctx.config, "gdd_start")))
        if today < start:
            return {}, ""
        now = self._now()
        key = (start, place["latitude"], place["longitude"])
        if self._past and self._past[0] == key and now - self._past[1] < ARCHIVE_EVERY:
            return self._past[2], ""
        base, extra = self._endpoint(ctx, "archive")
        before = start.replace(year=start.year - 1)
        yesterday = today - timedelta(days=1)
        spans = [(before, min(before + (today - start) + timedelta(days=60), yesterday))]
        if yesterday >= start:
            spans.append((start, yesterday))
        got: dict[date, tuple[float, float]] = {}
        try:
            for a, b in spans:
                body = await self._get(ctx, f"{base}/v1/archive", {
                    **place, "start_date": a.isoformat(), "end_date": b.isoformat(),
                    "daily": "temperature_2m_max,temperature_2m_min", "temperature_unit": "celsius", **extra})
                got.update(G.parse_archive(body))
        except (ConnectionError, AuthError, OSError, TimeoutError) as e:
            return (self._past[2] if self._past and self._past[0] == key else {}), str(e) or type(e).__name__
        except (KeyError, TypeError, AttributeError, ValueError):
            return (self._past[2] if self._past and self._past[0] == key else {}), "the archive answered " \
                                                                                  "something unexpected"
        self._past = (key, now, got)
        return got, ""

    # ---- publishing -------------------------------------------------------------------------------------------

    @staticmethod
    def _probe(ctx: Context, row: Mapping[str, Any]) -> float | None:
        """The value of one of your probes, or None when its source is not there, not fresh or states no number."""
        source, fact, kind = str(row.get("source")), str(row.get("fact")), row.get("value")
        state = ctx.source_state(source)
        if state is not None and not state.fresh:
            return None
        base = fact[:-len("value")] if fact.endswith("/value") else None
        if base and ctx.fact(source, base + "avail", 1) == 0:
            return None
        v = G.num(ctx.fact(source, fact))
        if v is None:
            return None
        if kind == "moisture":
            return round(v, 1) if 0 <= v <= 100 else None
        if base and str(ctx.fact(source, base + "unit", "")).strip().upper() in ("°F", "F"):
            v = (v - 32) * 5 / 9
        return round(v, 1) if -50 <= v <= 80 else None

    def build(self, ctx: Context, data: Mapping[str, Any]) -> Snapshot:
        cfg, now = ctx.config, self._now()
        tz = G.zone(data["tz"])
        today = datetime.fromtimestamp(now, tz).date()
        row = G.row_at(data["hours"], now)
        layers = G.layers_of(row)
        silent: list[str] = []
        probes = 0
        for sensor in (cfg.get("sensors") or [])[:MAX_SENSORS]:
            if sensor.get("layer") not in G.LAYER_NAMES:
                continue
            layer = layers[G.LAYER_NAMES.index(sensor["layer"])]
            key = "temp" if sensor.get("value") == "temperature" else "moisture"
            v = self._probe(ctx, sensor)
            if v is None:
                silent.append(f"{sensor['layer']} cm {sensor.get('value')}")
                continue
            layer[key], layer[f"{key}_sensor"] = v, True
            probes += 1

        night = G.night_of(data["hours"], now, tz)
        below = float(option(cfg, "frost_below"))
        ground_below = float(option(cfg, "ground_frost_below"))
        low, ground = night["low"], night["ground_low"]
        frost = None if low is None else low <= below
        ground_frost = None if ground is None else ground <= ground_below
        days = int(option(cfg, "water_balance_days"))
        water = G.water_of(data["days"], today, days)
        deficit = cfg.get("water_deficit")
        hours = G.hours_of(data, now, float(option(cfg, "max_wind")), float(option(cfg, "max_rain")),
                           int(option(cfg, "dry_after")))
        air = data.get("air")
        facts: dict[str, Any] = {
            "place": " ".join(str(cfg.get("name") or "").split()), "tz": tz.key, "read": int(data["read"]),
            "air": None if air is None else round(air, 1), "layers": layers, "soil_layer": G.SOIL_LAYER,
            "probes": probes, "probes_silent": ", ".join(silent), "dry_below": cfg.get("dry_below"),
            "wet_above": cfg.get("wet_above"), "night": night, "frost": frost, "ground_frost": ground_frost,
            "frost_below": below, "ground_frost_below": ground_below, "water": water,
            "deficit": deficit, "next_rain": G.next_rain(data["hours"], now), "hours": hours,
            "window": {"max_wind": float(option(cfg, "max_wind")), "max_rain": float(option(cfg, "max_rain")),
                       "dry_after": int(option(cfg, "dry_after"))},
            "gdd": self._degree_days(ctx, data, today),
            "credit": "Weather data by Open-Meteo.com", "licence": "CC BY 4.0", "credit_required": True}
        soil = layers[G.SOIL_LAYER]
        flat = {"air_temp": facts["air"], "soil_temp": soil["temp"], "soil_moisture": soil["moisture"],
                "frost_low": low, "ground_low": ground, "water_balance": water["balance"], "rain_total": water["rain"],
                "et0_total": water["et0"], "gdd_total": facts["gdd"]["total"]}
        facts.update({k: v for k, v in flat.items() if v is not None})
        facts["strip"] = "  ".join(x for x in (
            "" if frost is None else f"frost tonight {'likely' if frost or ground_frost else 'no'}, low {fmt(low, near(low, below))}°C",
            "" if water["balance"] is None else f"water {water_words(water['balance'])}") if x)
        return Snapshot(items=tuple(self._items(cfg, facts)), facts=facts)

    def _degree_days(self, ctx: Context, data: Mapping[str, Any], today: date) -> dict[str, Any]:
        cfg = ctx.config
        start = G.season_start(today, str(option(cfg, "gdd_start")))
        base, cap = float(option(cfg, "gdd_base")), float(option(cfg, "gdd_cap"))
        marks = [{"at": float(m["at"]), "name": " ".join(str(m["name"]).split())[:20]}
                 for m in cfg.get("gdd_marks") or []]
        out: dict[str, Any] = {"start": start.isoformat(), "base": base, "cap": cap, "marks": marks, "total": None,
                               "today": None, "missing": 0, "lead": None, "this": [], "last": [],
                               "error": str(data.get("past_error") or "")[:120]}
        if today < start:
            return out
        temps = dict(data.get("past") or {})
        for d, r in data["days"]:
            if d <= today and r.get("temperature_2m_max") is not None and r.get("temperature_2m_min") is not None:
                temps[d] = (r["temperature_2m_max"], r["temperature_2m_min"])
        days = (today - start).days + 1
        this, missing = G.cumulate(temps, start, days, base, cap)
        out.update(this=this, missing=missing)
        # a sum with more than a day in twenty missing would look like a cold season
        if missing <= max(1, days // 20):
            out["total"] = this[-1]
            if today in temps:
                out["today"] = round(G.degree_day(*temps[today], base, cap), 1)
        else:
            out["this"] = []
            out["error"] = out["error"] or f"{missing} days of the season are missing"
        before = start.replace(year=start.year - 1)
        have = 0
        while before + timedelta(days=have) < start and before + timedelta(days=have) in temps:
            have += 1
        if have >= days:
            out["last"] = G.cumulate(temps, before, have, base, cap)[0]
            if out["total"] is not None:
                out["lead"] = G.lead_days(this, out["last"])
        return out

    @staticmethod
    def _items(cfg: Mapping[str, Any], facts: Mapping[str, Any]) -> list[Item]:
        severity = str(cfg.get("frost_severity") or "off")
        night = facts["night"]
        if severity == "off":
            return []
        if facts["frost"] is None and facts["ground_frost"] is None:
            return [Item("frost", "Frost tonight", Severity.UNKNOWN, "no forecast for tonight")]
        found = bool(facts["frost"] or facts["ground_frost"])
        if not found:
            sev = Severity.OK
        else:
            sev = Severity.WARN if severity == "warn" else Severity.INFO
        where = "" if facts["frost"] or not found else "at the ground "
        value = night["low"] if facts["frost"] or not found else night["ground_low"]
        return [Item("frost", "Frost tonight", sev,
                     f"forecast low {where}{fmt(value, 1)}°C" if value is not None else "forecast")]

    async def poll(self, ctx: Context) -> Snapshot:
        return self.build(ctx, await self.fetch(ctx))

    async def run(self, ctx: Context) -> None:
        """One request per interval; in between the same answer is read again every minute, as the hour, the night
        and your own probes move on."""
        while True:
            data = await self.fetch(ctx)
            steps = max(1, int(ctx.interval // REPUBLISH))
            for _ in range(steps):
                ctx.publish(self.build(ctx, data))
                await asyncio.sleep(ctx.interval / steps)

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        f = snap.facts
        soil = f["layers"][G.SOIL_LAYER]
        extra = f"; {f['probes']} probe values" if f["probes"] else ""
        if f["probes_silent"]:
            extra += f"; no value from: {f['probes_silent']}"
        if f["gdd"]["error"]:
            extra += f"; degree days: {f['gdd']['error']}"
        return (f"connected; soil at 6 cm {fmt(soil['temp'], 1)}°C, {fmt(soil['moisture'])}% water, "
                f"tonight {fmt(f['night']['low'], 1)}°C{extra}")


# ---- widgets -------------------------------------------------------------------------------------------------------

def near(v: float | None, limit: Any) -> int:
    """Decimals of a temperature: one near its limit, where "0" would not say on which side it is."""
    return 1 if v is not None and limit is not None and abs(v - limit) < 1 else 0


def _stale(view: SourceView) -> bool:
    return view.status.state.value != "fresh"


def _clock(t: float, tz: str) -> str:
    return f"{datetime.fromtimestamp(t, zoneinfo(tz)):%H:%M}"


def _day_word(t: float, now: float, tz: str) -> str:
    z = zoneinfo(tz)
    d, today = datetime.fromtimestamp(t, z).date(), datetime.fromtimestamp(now, z).date()
    return "Today" if d == today else "Tomorrow" if d == today + timedelta(days=1) else f"{d:%a}"


def _lines(canvas: Canvas, lines: list[tuple[str, int, bool]]) -> None:
    for y, (text, colour, bold) in enumerate(lines[:canvas.h]):
        canvas.text_ellipsis(0, y, text, canvas.w, colour, bold=bold)


def frost_line(f: Mapping[str, Any], now: float) -> tuple[str, int, bool]:
    night = f["night"]
    if now > night["to"] or f.get("frost") is None:
        return "Frost tonight: not known", C_GREY, False
    low = f"low {fmt(night['low'], near(night['low'], f.get('frost_below')))}°C at {_clock(night['low_at'], f['tz'])}"
    if f["frost"]:
        return f"FROST LIKELY tonight: {low}", C_YELLOW, True
    if f.get("ground_frost"):
        return f"GROUND FROST: {fmt(night['ground_low'], near(night['ground_low'], f.get('ground_frost_below')))}°C, air {low}", C_YELLOW, True
    return f"No frost forecast: {low}", C_WHITE, True


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (60, 16), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "layers" not in view.facts:
            notice(canvas, view, "waiting for data" if not _stale(view) else "no data")
            return
        self.draw(view, canvas)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        raise NotImplementedError


class TodayWidget(_Widget):
    """Frost tonight, the soil, the water balance and the degree days; the soil layers where there is room."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f, old = view.facts, _stale(view)
        lines: list[tuple[str, int, bool]] = []
        water, gdd = f["water"], f["gdd"]
        if old:
            age = "" if view.age is None else f" ({int(view.age // 3600)} h old)"
            lines.append((f"Data is old{age}: no current values", C_GREY, True))
        else:
            lines.append(frost_line(f, view.now))
            night = f["night"]
            if night["ground_low"] is not None and view.now <= night["to"]:
                digits = near(night["ground_low"], f.get("ground_frost_below"))
                lines.append((f"At the ground about {fmt(night['ground_low'], digits)}°C", C_DIM, False))
            soil = f["layers"][f["soil_layer"]]
            lines.append((f"Soil {fmt(soil['temp'], 1)}°C at 6 cm, water {fmt(soil['moisture'])}%"
                          f" ({soil['from']}-{soil['to']} cm)", C_WHITE, False))
        lines.append((f"{water['count']} days: {water_words(water['balance'])}", C_CYAN, True))
        lines.append((f"rain {fmt(water['rain'])} mm, evaporated {fmt(water['et0'])} mm", C_DIM, False))
        since = date.fromisoformat(gdd["start"])
        if gdd["total"] is not None:
            lines.append((f"Degree days {fmt(gdd['total'])} since {since.day} {since:%b} (base {gdd['base']:g}°C)",
                          C_WHITE, False))
            if gdd["lead"] is not None:
                n = abs(gdd["lead"])
                lines.append(("as last year on this day" if not n else
                              f"{n} day{'s' if n != 1 else ''} {'ahead of' if gdd['lead'] > 0 else 'behind'} "
                              "last year", C_DIM, False))
        else:
            lines.append((f"Degree days: {gdd['error'] or f'start {since.day} {since:%b}'}", C_DIM, False))
        if f.get("probes_silent"):
            lines.append((f"probe silent, model value: {f['probes_silent']}", C_GREY, False))
        if not old and canvas.h >= len(lines) + 5:
            lines.append(("", C_DIM, False))
            lines.append(("Depth      Temp    Water", C_DIM, False))
            for layer in f["layers"]:
                probe = "  probe" if layer["temp_sensor"] or layer["moisture_sensor"] else ""
                depth = f"{layer['from']}-{layer['to']} cm"
                lines.append((f"{depth:<9}{fmt(layer['temp'], 1):>5}°C{fmt(layer['moisture']):>6}%{probe}", C_WHITE,
                              False))
        _lines(canvas, lines)


class WeekWidget(_Widget):
    """Rain against evapotranspiration, a row per day with two bars on one scale."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        water = view.facts["water"]
        days = water["days"]
        canvas.text_ellipsis(0, 0, f"{water['count']} days: {water_words(water['balance'])}", canvas.w, C_WHITE,
                             bold=True)
        rows = days[-max(1, canvas.h - 1):]
        top = max([1.0, *(v for d in days for v in (d["rain"], d["et0"]) if v is not None)])
        half = max(0, (canvas.w - 4) // 2)
        bar = max(0, half - 10)
        block = canvas.glyphs.spark[-1]
        for y, d in enumerate(rows, 1):
            canvas.text_ellipsis(0, y, f"{date.fromisoformat(d['date']):%a}", 3, C_DIM)
            for i, (key, word, colour) in enumerate((("rain", "rain", C_BLUE), ("et0", "evap", C_YELLOW))):
                x = 4 + i * half
                v = d[key]
                canvas.text_ellipsis(x, y, f"{word} {fmt(v, 1):>4}", min(9, canvas.w - x), colour if v else C_DIM)
                if v and bar:
                    canvas.text(x + 10, y, block * max(1, int(v / top * bar + 0.5)), colour)


class WindowsWidget(_Widget):
    """The dry and calm hours of the next day and a half, and the dry hours in daylight."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        rule = f["window"]
        if _stale(view):
            _lines(canvas, [("Dry and calm hours", C_WHITE, True), ("data is old", C_GREY, False)])
            return
        hours = [h for h in f["hours"] if h["t"] + 3600 > view.now]
        lines: list[tuple[str, int, bool]] = []
        for title, key in (("Dry and calm", "calm"), ("Dry", "dry")):
            lines.append((title, C_WHITE, True))
            found: dict[str, list[str]] = {}
            for a, b in G.windows_of(hours, key):
                found.setdefault(_day_word(a, view.now, f["tz"]), []).append(
                    f"{_clock(a, f['tz'])}-{_clock(b, f['tz'])}")
            lines += [(f"  {day:<9}{', '.join(spans)}", C_CYAN, False) for day, spans in found.items()]
            if not found:
                lines.append((f"  none in the next {len(hours)} hours", C_GREY, False))
        lines.append((f"daylight, wind to {rule['max_wind']:g} km/h, {rule['dry_after']} h dry after", C_DIM,
                      False))
        _lines(canvas, lines)


GardenPlugin.widgets = {"today": TodayWidget, "week": WeekWidget, "windows": WindowsWidget,
                        "problems": ProblemsWidget}
