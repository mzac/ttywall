"""weatherlink plugin: a Davis WeatherLink Live read through its local API, filling the weather data contract
(docs/weather-contract.md, #587).

Read-only: one ``GET <url>/v1/current_conditions`` per poll. Fields and units are those of Davis' published "WeatherLink
Live Local API" (degrees F, mph, inches of mercury, rain as counts of the collector named by ``rain_size``)."""

from __future__ import annotations

from typing import Any, Mapping

import ttywall.plugins._weather_pro as wpro
from ttywall.plugins._common import ProblemsWidget
from ttywall.plugins._station import StationPlugin, number, station_schema
import ttywall.plugins.weather as ow

RAIN_MM = {1: 0.254, 2: 0.2, 3: 0.1, 4: 0.0254}   # rain_size -> mm per count (0.01 in, 0.2 mm, 0.1 mm, 0.001 in)
ISS, BAR, INSIDE = 1, 3, 4                       # data_structure_type


def _f(v: Any) -> float | None:
    n = number(v)
    return None if n is None else (n - 32) * 5 / 9


def _times(v: Any, k: float) -> float | None:
    n = number(v)
    return None if n is None else n * k


def _range(v: Any, lo: float, hi: float) -> float | None:
    n = number(v)
    return n if n is not None and lo <= n <= hi else None


class WeatherLinkPlugin(StationPlugin):
    name = "weatherlink"
    title = "Weather station (Davis WeatherLink Live, local)"
    summary = "Davis stations through a WeatherLink Live on your network: outdoor, wind, barometer, rain, sun."
    keywords = ("weather station", "davis", "vantage", "weatherlink", "temperature", "rain", "wind")
    weather_fields = frozenset({
        "temperature", "feels_like", "dew_point", "humidity", "pressure", "pressure_station", "pressure_trend",
        "wind", "wind_gust", "wind_dir", "wind_period", "rain_rate", "rain_today", "rain_month", "rain_year", "uv",
        "solar", "observed_ts"})
    path = "/v1/current_conditions"
    what = "WeatherLink Live"
    config_schema = station_schema("http://192.0.2.21")
    config_schema["properties"]["txid"] = {
        "type": "integer", "minimum": 1, "maximum": 8, "title": "Transmitter ID",
        "description": "Only this transmitter's outdoor values. Empty: each value from the first transmitter that has "
                       "it (a station with a separate anemometer transmitter works as is)", "x-ttywall": {"order": 6}}

    def read(self, body: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
        if body.get("error"):
            raise ValueError("the device reported an error")
        data = body["data"]
        rows = [r for r in data["conditions"] if isinstance(r, Mapping)]
        iss = sorted((r for r in rows if r.get("data_structure_type") == ISS),
                     key=lambda r: number(r.get("txid")) or 0)
        if cfg.get("txid"):
            iss = [r for r in iss if r.get("txid") == cfg["txid"]]
            if not iss:
                raise ValueError("no such transmitter")
        bar = next((r for r in rows if r.get("data_structure_type") == BAR), {})
        inside = next((r for r in rows if r.get("data_structure_type") == INSIDE), {})

        def pick(key: str) -> Any:
            return next((r[key] for r in iss if r.get(key) is not None), None)

        gauge = next((r for r in iss if r.get("rainfall_daily") is not None and r.get("rain_size") in RAIN_MM), None)

        def rain(key: str) -> float | None:
            return None if gauge is None else _times(gauge.get(key), RAIN_MM[gauge["rain_size"]])

        wind = _times(pick("wind_speed_avg_last_2_min"), 0.44704)
        ts = number(data.get("ts"))
        out: dict[str, Any] = {
            "temperature": _f(pick("temp")),
            "humidity": _range(pick("hum"), 0, 100),
            "dew_point": _f(pick("dew_point")),
            "feels_like": _f(pick("thw_index")),
            "wind": wind,
            "wind_gust": _times(pick("wind_speed_hi_last_2_min"), 0.44704),
            "wind_dir": _range(pick("wind_dir_scalar_avg_last_2_min"), 0, 360),
            "wind_period": None if wind is None else 120,
            "rain_rate": rain("rain_rate_last"),
            "rain_today": rain("rainfall_daily"),
            "rain_month": rain("rainfall_monthly"),
            "rain_year": rain("rainfall_year"),
            "solar": number(pick("solar_rad")),
            "uv": _range(pick("uv_index"), 0, 30),
            "pressure": _times(bar.get("bar_sea_level"), 33.8639),
            "pressure_station": _times(bar.get("bar_absolute"), 33.8639),
            "pressure_trend": _times(bar.get("bar_trend"), 33.8639),
            "observed_ts": None if ts is None else int(ts),
            # indoor values are this source's own facts, not contract fields
            "indoor_temperature": _f(inside.get("temp_in")),
            "indoor_humidity": _range(inside.get("hum_in"), 0, 100),
        }
        return {k: v for k, v in out.items() if v is not None}


WeatherLinkPlugin.widgets = {"current": ow.CurrentWidget, "problems": ProblemsWidget,
                             **wpro.widgets_for(WeatherLinkPlugin.weather_fields)}
