"""What the weather page form in the page editor (#587, ``web/static/weatherpage.js``) knows: the cards of both styles of
the weather scene with the contract fields that feed them, and the fields a configured source can feed. Pure Python."""
from __future__ import annotations

from typing import Any, Iterable, Mapping

# what a Home Assistant weather.* entity can give; the other fields need a sensor mapped in ``weather_sensors``
HA_ENTITY = frozenset({"temperature", "feels_like", "dew_point", "humidity", "pressure", "wind", "wind_gust", "wind_dir", "uv",
                       "visibility", "cloud_cover", "condition", "condition_code", "temp_high", "temp_low", "hourly", "daily"})
OBS_HISTORY = "obs_history"     # not a contract field: only a source with the ``obs_table`` widget keeps it, never a fallback

# style -> (card key of wxdash.CARDS / wxpro.CARDS or "header", name, fields that fill it; () = drawn without a source)
PANELS: dict[str, tuple[tuple[str, str, tuple[str, ...]], ...]] = {
    "dashboard": (
        ("header", "Condition in the header", ("condition_code", "condition")),
        ("temp", "Outdoor temperature", ("temperature", "feels_like", "temp_high", "temp_low")),
        ("wind", "Wind", ("wind", "wind_gust", "wind_dir")),
        ("press", "Barometer", ("pressure",)),
        ("humid", "Humidity", ("humidity", "dew_point")),
        ("rain", "Rainfall", ("rain_today", "rain_rate", "rain_yesterday", "rain_month", "rain_year")),
        ("uv", "UV index", ("uv", "solar")),
        ("sun", "Sun & moon", ()),
        ("lightning", "Lightning", ("lightning_count", "lightning_dist", "lightning_time")),
        ("forecast", "Next 5 days", ("daily",)),
        ("history", "Last hours", ("temp_history", "pressure_history", "wind_history")),
    ),
    "pro": (
        ("header", "Condition in the header", ("condition_code", "condition")),
        ("temp", "Air temperature", ("temperature", "feels_like", "dew_point", "humidity", "temp_high", "temp_low")),
        ("wind", "Wind instrument", ("wind", "wind_gust", "wind_dir")),
        ("plot", "Station plot", ("temperature", "dew_point", "pressure", "wind")),
        ("baro", "Pressure and tendency", ("pressure", "pressure_tendency")),
        ("meteo", "Meteogram", ("temp_history", "pressure_history", "wind_history")),
        ("obs", "Observation table", (OBS_HISTORY,)),
        ("forecast", "Forecast", ("daily",)),
        ("rain", "Rain", ("rain_today", "rain_rate", "rain_yesterday", "rain_month", "rain_year")),
        ("sky", "Sun, UV and moon", ()),
        ("lightning", "Lightning", ("lightning_count", "lightning_dist", "lightning_time")),
    ),
}


def source_fields(ptype: str, declared: Iterable[str], options: Mapping[str, Any], widgets: Iterable[str] = ()) -> list[str]:
    """The fields one configured source can feed: what its type declares (``weather_fields``), narrowed where the
    instance's options say that part of it is off."""
    fields = set(declared or ())
    if "obs_table" in set(widgets or ()):
        fields.add(OBS_HISTORY)
    if ptype == "weatherflow" and str(options.get("mode") or "udp") == "udp":
        fields -= {"hourly", "daily", "condition", "condition_code"}      # the forecast comes from the Tempest cloud
    elif ptype == "homeassistant":
        sensors = options.get("weather_sensors")
        mapped = {k for k, v in sensors.items() if v} if isinstance(sensors, Mapping) else set()
        if mapped & {"pressure", "pressure_station"}:
            mapped |= {"pressure_trend", "pressure_tendency"}
        if options.get("weather_entity"):
            mapped |= HA_ENTITY
        fields &= mapped
    elif ptype == "mqtt_topic":
        mapped = {str(line).split()[0] for line in options.get("weather") or [] if str(line).strip()}
        if "condition_code" in mapped:
            mapped.add("condition")
        fields &= mapped
    elif ptype == "rtl433":
        words = [w.partition("=") for line in options.get("devices") or [] for w in str(line).split()[1:]]
        if not any(k == "weather" and (not eq or v.lower() in ("1", "true", "yes", "on")) for k, eq, v in words):
            fields = set()
    return sorted(fields)
