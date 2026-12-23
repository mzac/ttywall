"""ecowitt plugin: an Ecowitt gateway or console (GW1000/1100/2000/3000 and others) read through its local HTTP API,
filling the weather data contract (docs/weather-contract.md, #587).

Read-only: one ``GET <url>/get_livedata_info`` per poll, nothing else (the API also has ``set_*`` calls; none is made).
Ecowitt's own document of
this API was not at hand: the field ids follow independent open implementations of it. Every value is text that carries its
unit (``"29.40inHg"``) or has a ``unit`` beside it, in whatever units the gateway is set to."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import ttywall.plugins._weather_pro as wpro
from ttywall.plugins._common import ProblemsWidget
from ttywall.plugins._station import StationPlugin, number, station_schema
import ttywall.plugins.weather as ow

_VALUE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(.*?)\s*$")

# unit text (lower case) -> to the base unit
_TEMP = {"c": lambda v: v, "°c": lambda v: v, "℃": lambda v: v,
         "f": lambda v: (v - 32) * 5 / 9, "°f": lambda v: (v - 32) * 5 / 9, "℉": lambda v: (v - 32) * 5 / 9}
_SPEED = {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704, "knots": 0.514444, "kn": 0.514444, "ft/s": 0.3048}
_PRESSURE = {"hpa": 1.0, "inhg": 33.8639, "mmhg": 1.33322, "kpa": 10.0}
_LENGTH = {"mm": 1.0, "in": 25.4, "mm/hr": 1.0, "in/hr": 25.4, "mm/h": 1.0, "in/h": 25.4}
_DIST = {"km": 1.0, "mi": 1.609344, "miles": 1.609344, "nmi": 1.852}
_LUX = {"lux": 1.0, "klux": 1000.0, "fc": 10.7639, "kfc": 10763.9}


def split(entry: Any, key: str = "val", unit: str = "unit") -> tuple[float | None, str]:
    """``(number, unit text)`` of a value such as ``"0.00mph"``, or ``"79.2"`` with ``unit: "F"``."""
    if not isinstance(entry, Mapping):
        return None, ""
    m = _VALUE.match(str(entry.get(key, "")))
    if not m:
        return None, ""
    return number(m.group(1)), str(m.group(2) or entry.get(unit, "")).strip().lower()


def _convert(table: Mapping[str, Any], entry: Any, key: str = "val") -> float | None:
    v, u = split(entry, key)
    k = table.get(u)
    if v is None or k is None:
        return None
    return k(v) if callable(k) else v * k


def _by_id(rows: Any) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for r in rows if isinstance(rows, list) else ():
        if isinstance(r, Mapping):
            out.setdefault(str(r.get("id", "")).lower(), r)
    return out


def _first(rows: Any) -> Mapping[str, Any]:
    return rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], Mapping) else {}


def _plain(entry: Any, lo: float, hi: float, key: str = "val") -> float | None:
    v, _ = split(entry, key)
    return v if v is not None and lo <= v <= hi else None


class EcowittPlugin(StationPlugin):
    name = "ecowitt"
    title = "Weather station (Ecowitt, local)"
    summary = "Ecowitt gateway or console read on your network: outdoor, wind, pressure, rain, sun, lightning."
    keywords = ("weather station", "ecowitt", "gw1100", "gw2000", "wittboy", "temperature", "rain", "wind")
    weather_fields = frozenset({
        "temperature", "feels_like", "dew_point", "humidity", "pressure", "pressure_station", "wind", "wind_gust",
        "wind_dir", "rain_rate", "rain_today", "rain_month", "rain_year", "uv", "solar", "illuminance",
        "lightning_dist", "lightning_time", "observed_ts"})
    path = "/get_livedata_info"
    what = "the Ecowitt gateway"
    config_schema = station_schema("http://192.0.2.20")
    config_schema["properties"].update({
        "rain_gauge": {"enum": ["auto", "tipping", "piezo"], "default": "auto", "title": "Rain gauge",
                       "description": "auto: the tipping bucket gauge when there is one, else the piezoelectric one",
                       "x-ttywall": {"order": 6}},
        "timezone": {"type": "string", "maxLength": 64, "title": "Gateway time zone",
                     "description": "IANA name such as Europe/Oslo, the zone the gateway's clock is set to. Needed "
                                    "for the last lightning strike; empty: no lightning fields",
                     "x-ttywall": {"order": 7}},
    })

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        if options.get("timezone"):
            try:
                ZoneInfo(str(options["timezone"]))
            except (ZoneInfoNotFoundError, ValueError):
                return ["timezone"], "unknown time zone: use an IANA name such as Europe/Oslo"
        return super().check_config(options, interval=interval)

    def read(self, body: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(body, Mapping) or not ("common_list" in body or "wh25" in body):
            raise ValueError("not a get_livedata_info answer")
        c = _by_id(body.get("common_list"))
        inside = _first(body.get("wh25"))
        gauge = cfg.get("rain_gauge") or "auto"
        rain = _by_id(body.get("rain") if gauge != "piezo" else body.get("piezoRain"))
        if gauge == "auto" and not rain:
            rain = _by_id(body.get("piezoRain"))
        light = c.get("0x15")
        lux = _convert(_LUX, light)
        sv, su = split(light)
        out: dict[str, Any] = {
            "temperature": _convert(_TEMP, c.get("0x02")),
            "humidity": _plain(c.get("0x07"), 0, 100),
            "feels_like": _convert(_TEMP, c.get("3")),
            "dew_point": _convert(_TEMP, c.get("0x03")),
            "wind": _convert(_SPEED, c.get("0x0b")),
            "wind_gust": _convert(_SPEED, c.get("0x0c")),
            "wind_dir": _plain(c.get("0x0a"), 0, 360),
            "solar": sv if su in ("w/m2", "w/m²") else None,
            "illuminance": None if lux is None else round(lux),
            "uv": _plain(c.get("0x17"), 0, 30),
            "rain_rate": _convert(_LENGTH, rain.get("0x0e")),
            "rain_today": _convert(_LENGTH, rain.get("0x10")),
            "rain_month": _convert(_LENGTH, rain.get("0x12")),
            "rain_year": _convert(_LENGTH, rain.get("0x13")),
            "pressure": _convert(_PRESSURE, inside, "rel"),
            "pressure_station": _convert(_PRESSURE, inside, "abs"),
            # indoor values are this source's own facts, not contract fields
            "indoor_temperature": _convert(_TEMP, inside, "intemp"),
            "indoor_humidity": _plain(inside, 0, 100, "inhumi"),
        }
        strike = _first(body.get("lightning"))
        if cfg.get("timezone") and strike:
            dist = _convert(_DIST, strike, "distance")
            try:
                when = datetime.fromisoformat(str(strike.get("date"))).replace(tzinfo=ZoneInfo(str(cfg["timezone"])))
            except (ValueError, ZoneInfoNotFoundError):
                when = None
            if dist is not None and when is not None:
                out["lightning_dist"], out["lightning_time"] = dist, int(when.timestamp())
        return out


EcowittPlugin.widgets = {"current": ow.CurrentWidget, "problems": ProblemsWidget,
                         **wpro.widgets_for(EcowittPlugin.weather_fields)}
