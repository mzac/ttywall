"""Synthetic weather facts (the data contract) for the scene tests and the preview pictures."""
from __future__ import annotations

import math

T = 1_781_360_820.0     # 2026-06-13 14:27:00 UTC


def series(n, f):
    return [round(f(i / (n - 1)), 2) for i in range(n)]


def full(storm: bool = False) -> dict:
    rows = [{"ts": (int(T) // 3600) * 3600 - 3600 * i, "time": f"{(14 - i) % 24:02d}:00", "wind": 8.0, "wind_gust": 15.0, "wind_dir": 220,
             "temp": 18.0, "dew_point": 11.0, "humidity": 55, "pressure": 1016.0, "rain": 0.0, "partial": i == 0} for i in range(24)]
    f = {"temp_unit": "°C", "wind_unit": "km/h", "pressure_unit": "hPa", "rain_unit": "mm", "dist_unit": "km",
         "temperature": 21.4, "feels_like": 21.9, "dew_point": 12.8, "humidity": 58, "pressure": 1016.4, "pressure_trend": -1.2,
         "wind": 14, "wind_gust": 23, "wind_lull": 7, "wind_dir": 225, "wind_period": 600, "rain_rate": 0.0, "rain_today": 0.4,
         "rain_yesterday": 3.2, "rain_month": 41.6, "rain_year": 388.2, "uv": 6, "solar": 742, "lightning_count": 0,
         "lightning_dist": 22, "lightning_time": T - 4 * 86400, "condition": "Partly cloudy", "condition_code": "partly_cloudy",
         "observed_ts": T - 4, "temp_high": 23.1, "temp_low": 11.8, "temp_high_time": "13:52", "temp_low_time": "05:41",
         "history_hours": 24, "outlook": "Fair, cloud increasing later", "obs_history": rows, "wind_2min": 14, "wind_2min_dir": 225,
         "wind_10min_max": 23, "wind_10min_min": 7, "wind_dir_min": 205, "wind_dir_max": 252, "pressure_tendency": 6,
         "temp_history": series(48, lambda x: 16 + 5 * math.sin(6 * x)), "pressure_history": series(48, lambda x: 1018 - 2 * x),
         "wind_history": series(24, lambda x: 6 + 4 * x), "wind_gust_history": series(24, lambda x: 10 + 6 * x),
         "rain_history": [0.0] * 22 + [0.3, 0.1],
         "daily": [{"date": f"2026-06-{13 + i}", "high": 20 + i, "low": 10 + i, "pop": 10 * i, "code": c}
                   for i, c in enumerate(("partly_cloudy", "clear", "rain", "thunderstorm", "cloudy", "fog"))]}
    if storm:
        f.update(condition="Thunderstorm", condition_code="thunderstorm", wind=52, wind_gust=81, wind_10min_max=81, rain_rate=38.2,
                 lightning_count=47, lightning_dist=6, lightning_time=T - 60, pressure_trend=-7.5)
    return f
