"""The weather data contract (issue #587): one set of fact names every weather source fills and every weather
widget reads (``docs/weather-contract.md``).

A source declares ``provides = ("weather",)`` and ``weather_fields`` (the contract fields it fills) and publishes
plain facts. Every field is optional; a widget shows what exists and ``---`` for the rest. Values are in the
source's own units, each with a companion unit fact (``temp_unit``, ``wind_unit``, ``pressure_unit``, ``rain_unit``,
``dist_unit``); conversion for display happens in the widgets, never here. Names from before the contract stay
published (``LEGACY``) and :func:`get` reads either.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

# field -> (unit fact or "", what it is). The unit fact is published next to the value.
FIELDS: dict[str, tuple[str, str]] = {
    "temperature": ("temp_unit", "air temperature"),
    "feels_like": ("temp_unit", "apparent temperature (heat index / wind chill)"),
    "dew_point": ("temp_unit", "dew point"),
    "humidity": ("", "relative humidity, percent"),
    "pressure": ("pressure_unit", "pressure reduced to sea level (QNH style)"),
    "pressure_station": ("pressure_unit", "pressure at the station"),
    "pressure_trend": ("pressure_unit", "change over 3 hours"),
    "pressure_tendency": ("", "WMO tendency code 0-8 (WMO 0200)"),
    "wind": ("wind_unit", "mean wind speed over wind_period"),
    "wind_gust": ("wind_unit", "gust (peak) over the same window"),
    "wind_lull": ("wind_unit", "lull (minimum) over the same window"),
    "wind_dir": ("", "direction the wind blows from, degrees"),
    "wind_period": ("", "averaging period of wind in seconds (3, 120, 600 ...)"),
    "wind_dir_hist": ("", "samples per 45-degree sector over the last 10 minutes, 8 counts, N first"),
    "wind_dir_hist16": ("", "the same in 16 sectors of 22.5 degrees"),
    "wind_dir_bands": ("", "16 sectors x 4 speed bands (Beaufort 0-2, 3-4, 5-6, 7+) of sample counts"),
    "rain_rate": ("rain_unit", "rain per hour now"),
    "rain_today": ("rain_unit", "rain since local midnight"),
    "rain_yesterday": ("rain_unit", "rain yesterday"),
    "rain_month": ("rain_unit", "rain this month"),
    "rain_year": ("rain_unit", "rain this year"),
    "uv": ("", "UV index"),
    "solar": ("", "solar radiation, W/m2"),
    "illuminance": ("", "illuminance, lux"),
    "lightning_count": ("", "strikes in the last hour"),
    "lightning_dist": ("dist_unit", "distance of the last strike"),
    "lightning_time": ("", "time of the last strike, epoch seconds"),
    "lightning_3h": ("", "strikes in the last 3 hours"),
    "lightning_band_edges": ("dist_unit", "ring edges of lightning_bands, ascending (2-6 distances)"),
    "lightning_bands": ("", "strikes in the last 3 hours per distance zone, one more than lightning_band_edges"),
    "strikes": ("dist_unit", "recent strikes: list of [minutes ago, distance], newest first"),
    "visibility": ("dist_unit", "visibility"),
    "aqi": ("", "air quality index on the scale aqi_scale"),
    "aqi_scale": ("", "us (0-500) or eu (European index, 0-100 and above)"),
    "pm2_5": ("", "fine particles, ug/m3"),
    "pm10": ("", "coarse particles, ug/m3"),
    "ozone": ("", "ozone, ug/m3"),
    "no2": ("", "nitrogen dioxide, ug/m3"),
    "so2": ("", "sulphur dioxide, ug/m3"),
    "pollen_tree": ("", "tree pollen, grains/m3"),
    "pollen_grass": ("", "grass pollen, grains/m3"),
    "pollen_weed": ("", "weed pollen, grains/m3"),
    "cloud_cover": ("", "cloud cover, percent"),
    "condition": ("", "condition text for display"),
    "condition_code": ("", "one of CONDITIONS"),
    "observed_ts": ("", "observation time, epoch seconds"),
    "sunrise_ts": ("", "today's sunrise, epoch seconds"),
    "sunset_ts": ("", "today's sunset, epoch seconds"),
    "day_length_change": ("", "day length against yesterday, minutes"),
    "temp_high": ("temp_unit", "today's high"),
    "temp_low": ("temp_unit", "today's low"),
    "temp_high_time": ("", "time of the high, HH:MM local"),
    "temp_low_time": ("", "time of the low, HH:MM local"),
    "hourly": ("", "forecast hours: list of {time, temp, pop, code}, optionally feels, rain, wind, gust, is_day"),
    "daily": ("", "forecast days: list of {date, high, low, rain, pop, code}"),
    "temp_history": ("temp_unit", "evenly spaced list ending now (meteogram)"),
    "pressure_history": ("pressure_unit", "evenly spaced list ending now"),
    "wind_history": ("wind_unit", "evenly spaced list ending now"),
    "wind_dir_history": ("", "evenly spaced list of wind directions in degrees ending now (null = unknown)"),
    "rain_history": ("rain_unit", "evenly spaced list ending now"),
    "temp_history_long": ("temp_unit", "optional: the same over a longer time, history_long_hours (a graph's 48 h span)"),
    "pressure_history_long": ("pressure_unit", "optional, as temp_history_long"),
    "wind_history_long": ("wind_unit", "optional, as temp_history_long"),
    "wind_dir_history_long": ("", "optional, as temp_history_long (null = unknown)"),
    "rain_history_long": ("rain_unit", "optional, as temp_history_long"),
    "history_long_hours": ("", "hours the *_history_long lists cover (they end now and are equally long)"),
}
UNIT_FACTS = ("temp_unit", "wind_unit", "pressure_unit", "rain_unit", "dist_unit")

# contract name -> names used before the contract; both stay published
LEGACY: dict[str, tuple[str, ...]] = {
    "feels_like": ("apparent",),
    "temp_high": ("high",),
    "temp_low": ("low",),
    "lightning_count": ("lightning_1h",),
    "lightning_time": ("lightning_last_ts",),
    "pressure_tendency": ("tendency_code",),
}

CONDITIONS = ("clear", "partly_cloudy", "cloudy", "fog", "drizzle", "rain", "heavy_rain", "snow", "sleet", "hail",
              "thunderstorm", "windy", "unknown")

CONDITION_LABELS = {"clear": "Clear", "partly_cloudy": "Part cloudy", "cloudy": "Cloudy", "fog": "Fog",
                    "drizzle": "Drizzle", "rain": "Rain", "heavy_rain": "Heavy rain", "snow": "Snow", "sleet": "Sleet",
                    "hail": "Hail", "thunderstorm": "Thunderstorm", "windy": "Windy", "unknown": "Unknown"}

_WMO = {0: "clear", 1: "clear", 2: "partly_cloudy", 3: "cloudy", 45: "fog", 48: "fog", 51: "drizzle", 53: "drizzle",
        55: "drizzle", 56: "sleet", 57: "sleet", 61: "rain", 63: "rain", 65: "heavy_rain", 66: "sleet", 67: "sleet",
        71: "snow", 73: "snow", 75: "snow", 77: "snow", 80: "rain", 81: "rain", 82: "heavy_rain", 85: "snow",
        86: "snow", 95: "thunderstorm", 96: "hail", 99: "hail"}
_HA = {"clear-night": "clear", "sunny": "clear", "partlycloudy": "partly_cloudy", "cloudy": "cloudy", "fog": "fog",
       "rainy": "rain", "pouring": "heavy_rain", "snowy": "snow", "snowy-rainy": "sleet", "hail": "hail",
       "lightning": "thunderstorm", "lightning-rainy": "thunderstorm", "windy": "windy", "windy-variant": "windy",
       "exceptional": "unknown"}


def condition_from_wmo(code: Any) -> str:
    """WMO weather interpretation code (Open-Meteo ``weather_code``) -> one of ``CONDITIONS``."""
    if isinstance(code, bool) or not isinstance(code, int):
        return "unknown"
    return _WMO.get(code, "unknown")


def condition_from_ha(state: Any) -> str:
    """Home Assistant ``weather`` entity state -> one of ``CONDITIONS``."""
    return _HA.get(str(state), "unknown")


def get(facts: Mapping[str, Any], name: str, default: Any = None) -> Any:
    """A contract field from a source's facts: the contract name, else a name used before the contract."""
    for key in (name, *LEGACY.get(name, ())):
        v = facts.get(key)
        if v is not None:
            return v
    return default


def daylight(facts: Mapping[str, Any], t: float) -> bool | None:
    """Is it day at the source's place at ``t`` (epoch seconds)? ``None`` when the source does not say. In order: the
    fact ``is_day`` (the source's own word for its observation), ``sun_up`` (the sun's position), then
    ``sunrise_ts``/``sunset_ts`` (of a day near ``t``: older ones say nothing)."""
    for name in ("is_day", "sun_up"):
        if isinstance(facts.get(name), bool):
            return facts[name]
    rise, sset = (facts.get(n) for n in ("sunrise_ts", "sunset_ts"))
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (rise, sset)):
        return None
    if not (rise < sset and abs(t - rise) < 2 * 86400):
        return None
    return rise <= t < sset


def daylight_hour(facts: Mapping[str, Any], row: Mapping[str, Any], tz: str) -> bool | None:
    """``daylight`` for one row of the source's ``hourly`` forecast: the row's own ``is_day``, else the row's time of day
    against ``sunrise_ts``/``sunset_ts`` (of a day near it; a time without a zone is in ``tz``). ``None``: unknown."""
    if isinstance(row.get("is_day"), bool):
        return row["is_day"]
    rise, sset = (facts.get(n) for n in ("sunrise_ts", "sunset_ts"))
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (rise, sset)):
        return None
    try:
        dt = datetime.fromisoformat(str(row.get("time")).replace("Z", "+00:00"))
        t = (dt if dt.tzinfo else dt.replace(tzinfo=ZoneInfo(tz or "UTC"))).timestamp()
    except Exception:  # noqa: BLE001 - no time, or an unknown zone name
        return None
    if not (0 < sset - rise < 86400 and abs(t - rise) < 3 * 86400):
        return None
    return (t - rise) % 86400 < sset - rise          # the sun moves a few minutes a day at most: near enough


def alias(facts: dict[str, Any]) -> dict[str, Any]:
    """Make the contract names and the older names agree (fills whichever side is missing); returns ``facts``."""
    for name, old in LEGACY.items():
        v = get(facts, name)
        if v is None:
            continue
        for key in (name, *old):
            facts.setdefault(key, v)
    return facts


def tendency_from_series(p3: Any, p_mid: Any, p0: Any) -> tuple[int | None, float | None]:
    """WMO tendency code 0-8 and the 3 h change from the pressure 3 h ago, 1.5 h ago and now (any one unit; the code
    thresholds are hPa, so pass hPa). For sources that only have a few hourly values (not the Tempest, which keeps its
    own history). Nothing is guessed: a missing value gives ``(None, None)``."""
    nums = [v if isinstance(v, (int, float)) and not isinstance(v, bool) else None for v in (p3, p_mid, p0)]
    if None in nums:
        return None, None
    from ttywall.plugins._tempest import tendency_code
    return tendency_code(*nums), round(nums[2] - nums[0], 2)


def without_wind(rows: Any) -> Any:
    """Hourly rows without their wind speeds (used when they are in another unit than the source's ``wind_unit``)."""
    if not isinstance(rows, list):
        return rows
    return [{k: v for k, v in r.items() if k not in ("wind", "gust")} if isinstance(r, Mapping) else r for r in rows]


def declared_fields(cls: Any) -> frozenset[str]:
    return frozenset(getattr(cls, "weather_fields", ()) or ())


def check_facts(facts: Mapping[str, Any], fields: Iterable[str]) -> list[str]:
    """Problems of a source's published facts against the contract (used by ``scripts/plugin-check`` and tests)."""
    declared = set(fields)
    problems = [f"weather_fields names unknown field {n!r}" for n in sorted(declared - set(FIELDS))]
    for name in sorted(declared & set(FIELDS)):
        unit = FIELDS[name][0]
        if facts.get(name) is not None and unit and not facts.get(unit):
            problems.append(f"{name} is published without {unit}")
    for name in sorted(set(FIELDS) & set(facts)):
        if name not in declared and facts[name] is not None:
            problems.append(f"{name} is published but not in weather_fields")
    cc = facts.get("condition_code")
    if cc is not None and cc not in CONDITIONS:
        problems.append(f"condition_code {cc!r} is not one of CONDITIONS")
    return problems


# the unit facts a field's value is in (``hourly``/``daily`` rows carry temperatures and rain amounts)
_UNITS_OF: dict[str, tuple[str, ...]] = {
    **{name: ((unit,) if unit else ()) for name, (unit, _what) in FIELDS.items()},
    "hourly": ("temp_unit", "rain_unit"), "daily": ("temp_unit", "rain_unit")}


def unit_key(unit: Any) -> str:
    """A unit text compared loosely: ``°C`` = ``C`` = ``c``, ``mm/h`` = ``mm`` (rain_rate shares rain_unit)."""
    u = str(unit or "").replace("°", "").replace(" ", "").strip().lower()
    return u[:-2] if u.endswith("/h") and u not in ("km/h", "mi/h") else u


def merge(primary: Mapping[str, Any], *fallbacks: Mapping[str, Any]) -> dict[str, Any]:
    """The facts of ``primary`` with the contract fields it lacks filled from ``fallbacks`` in order (a weather page's
    ``fallback`` sources). A field is taken from a fallback only when its unit facts agree with what the result already
    has (no conversion here: the widgets convert); a unit the result does not have yet is taken with the first field
    that needs it, unless the result already holds values in that unit group without a unit. Only contract fields and
    their unit facts are taken from a fallback, never a source's own facts."""
    out = dict(primary)
    for name, old in LEGACY.items():   # read older names as the contract's
        if out.get(name) is None and get(out, name) is not None:
            out[name] = get(out, name)
    for fb in fallbacks:
        if not fb:
            continue
        for name in FIELDS:
            if out.get(name) is not None:
                continue
            v = get(fb, name)
            if v is None:
                continue
            units = _UNITS_OF.get(name, ())
            ok = True
            for u in units:
                have = out.get(u)
                if have:
                    if unit_key(have) != unit_key(fb.get(u)):
                        ok = False
                elif any(out.get(n) is not None for n, us in _UNITS_OF.items() if u in us):
                    ok = False   # values in this group already, unit unknown: do not mix
            if not ok:
                continue
            if name == "hourly" and unit_key(out.get("wind_unit")) != unit_key(fb.get("wind_unit")):
                v = without_wind(v)   # the rows' wind speeds would be read in the wrong unit
            out[name] = v
            for u in units:
                if not out.get(u) and fb.get(u):
                    out[u] = fb[u]
    return alias(out)
