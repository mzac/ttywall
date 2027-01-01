"""Shared part of the local weather station sources (``ecowitt``, ``weatherlink``; issue #587): one GET of a JSON
document on the LAN, unit conversion and the contract facts (docs/weather-contract.md).

A source turns its device's answer into *base* values (temperature in degrees C, wind in m/s, pressure in hPa, rain in
mm, distance in km); :class:`StationPlugin` converts them to the units chosen in the source's options and publishes
them with the unit facts. A value the device did not send, or sent in a unit that is not known, is left out."""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Mapping

import ttywall.plugins._weather as wx
import ttywall.plugins.weather as ow
from ttywall.plugin_api import Context, Item, Plugin, Severity, Snapshot
from ttywall.plugins._common import private_url

MIN_INTERVAL = 10.0
MAX_BYTES = 512 * 1024
MS_TO = {"kmh": 3.6, "ms": 1.0, "mph": 2.236936, "kn": 1.943844}

TEMPERATURES = ("temperature", "feels_like", "dew_point", "indoor_temperature")
WINDS = ("wind", "wind_gust")
PRESSURES = ("pressure", "pressure_station", "pressure_trend")
RAINS = ("rain_rate", "rain_today", "rain_month", "rain_year")


def number(v: Any) -> float | None:
    """A finite number from a JSON number or numeric text; anything else (``--``, ``None``, a bool) is None."""
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    try:
        f = float(v)
    except (ValueError, OverflowError):
        return None
    return f if f - f == 0 else None


def station_schema(example: str) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Device address",
                    "description": f"The device on your network, e.g. {example}", "x-ttywall": {"order": 1}},
            "name": {"type": "string", "maxLength": 40, "title": "Station name",
                     "description": "Shown on the current widget. Empty: Weather", "x-ttywall": {"order": 3}},
            "units": {"enum": ["metric", "imperial"], "default": "metric", "title": "Units",
                      "description": "metric: C, km/h, mm, hPa. imperial: F, mph, inch, inHg. Whatever unit the "
                                     "device reports in is converted", "x-ttywall": {"order": 4}},
            "wind_unit": {"enum": ["kmh", "ms", "mph", "kn"], "title": "Wind speed unit",
                          "description": "Empty: km/h (metric) or mph (imperial)", "x-ttywall": {"order": 5}},
        },
    }


class StationPlugin(Plugin):
    """Base class: a subclass sets ``path``, ``what`` and implements :meth:`read`."""

    api = 1
    category = "weather"
    page_scenes = ("weather", "daypicture")
    provides = ("weather",)
    default_interval = 30.0
    path = ""
    what = ""

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "poll the device every 10s or slower"
        url = str(options.get("url") or "")
        if url and not url.startswith(("http://", "https://")):
            return ["url"], "start the address with http:// (or https:// behind a proxy)"
        return None

    def read(self, body: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
        """The device's answer as base values (see the module text); a value it lacks is None or absent."""
        raise NotImplementedError

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        base = str(cfg["url"]).rstrip("/")
        with private_url(self.what):
            async with ctx.http().get(f"{base}{self.path}", headers={"Accept": "application/json"}) as r:
                if r.status != 200:
                    raise ConnectionError(f"{self.what} answered HTTP {r.status}")
                raw = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    raw += chunk
                    if len(raw) > MAX_BYTES:
                        raise ValueError(f"{self.what} answered more than {MAX_BYTES // 1024} KiB")
        try:
            values = self.read(json.loads(bytes(raw)), cfg)
        except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError, RecursionError) as e:
            raise ValueError(f"unexpected answer from {self.what} ({type(e).__name__})") from None
        facts = self._facts(values, cfg)
        t = facts.get("temperature")
        facts["strip"] = f"{ow._fmt(t)}{facts['temp_unit']}" if t is not None else "no outdoor temperature"
        return Snapshot(items=(Item("current", str(facts["place"]), Severity.OK, facts["strip"],
                                    labels={"kind": "weather"}),), facts=facts)

    def _facts(self, v: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
        units = cfg.get("units") or "metric"
        wind = cfg.get("wind_unit") or ow.DEFAULT_WIND[units]
        imp = units == "imperial"
        out: dict[str, Any] = {}
        for k, x in v.items():
            if x is None:
                continue
            if k in TEMPERATURES:
                x = round(x * 9 / 5 + 32 if imp else x, 1)
            elif k in WINDS:
                x = round(x * MS_TO[wind], 1)
            elif k in PRESSURES:
                x = round(x * 0.0295300, 2) if imp else round(x, 1)
            elif k in RAINS:
                x = round(x / 25.4, 2) if imp else round(x, 1)
            elif k == "lightning_dist" and imp:
                x = round(x * 0.621371, 1)
            out[k] = x
        name = str(cfg.get("name") or "").strip()
        out.setdefault("temperature", None)
        out.update(place=name or "Weather", temp_unit=ow.TEMP_UNITS[units], wind_unit=ow.WIND_UNITS[wind],
                   rain_unit=ow.RAIN_UNITS[units], pressure_unit="inHg" if imp else "hPa",
                   dist_unit="mi" if imp else "km")
        out.setdefault("observed_ts", int(self._now()))
        return wx.alias(out)

    async def test(self, ctx: Context) -> str:
        f = (await self.poll(ctx)).facts
        return f"connected; {f['place']}: {f['strip']}"
