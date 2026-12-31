"""Synthetic data of the tide and surf page (#786): an invented beach, "Example Bay" (the sun and moon are computed for
36 N 0 E, local time = UTC, the beach looks west). The tide is a small harmonic model (M2 + S2 + one diurnal term) that
follows the moon's age, as in the approved design mockup."""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import ttywall.core.astro as astro
import ttywall.plugins._tides as td
from ttywall.core.state import Item, Severity, SourceState, SourceStatus, SourceView

UTC = timezone.utc
NOW = datetime(2026, 6, 24, 14, 27, tzinfo=UTC).timestamp()
NIGHT = datetime(2026, 6, 30, 21, 40, tzinfo=UTC).timestamp()
WARNING = datetime(2026, 7, 3, 7, 12, tzinfo=UTC).timestamp()
LAT, LON = 36.0, 0.0
OPTIONS = {"marine": "surf", "weather": "wx", "title": "Example Surf Shop", "subtitle": "open 9 to 6",
           "hour_format": "12h", "server_tz": "UTC", "tz": "", "hours": 48, "units": "inherit", "height_unit": "",
           "temperature_unit": "", "wind_unit": "", "beach_facing": None, "alerts": True}
STEP = 360


def mixed(t: float) -> float:
    """Height in metres: spring and neap, one diurnal term."""
    hs = 2 * math.pi * ((t / 3600.0) % 24 - 12) / 24
    d = 2 * math.pi * (((t - 947182440.0) / 86400.0) % 29.530588) / 29.530588
    return (1.05 + 0.62 * math.cos(2 * (hs - d) - math.radians(50)) + 0.22 * math.cos(2 * hs - math.radians(90))
            + 0.12 * math.cos(hs - d - math.radians(200)))


def diurnal(t: float) -> float:
    """One high and one low a day."""
    return 1.0 + 0.7 * math.cos(2 * math.pi * t / (24.84 * 3600))


def _status(state: SourceState, last_ok: float, error: str | None = None) -> SourceStatus:
    return SourceStatus(state=state, last_ok=last_ok, last_error=error)


def sun_rows(now: float, tz: str, lat: float = LAT, lon: float = LON) -> list[dict]:
    today = td.local_date(now, tz)
    out = []
    for n in range(-1, 9):
        day = today + timedelta(days=n)
        s = astro.sun_times(lat, lon, day, tz)
        rise, sset = astro.moon_times(lat, lon, td.midnight(day, tz))
        high = astro.sun_altitude(lat, lon, astro.sun_point(s.noon))
        out.append({"date": day.isoformat(), "first_light": s[0], "sunrise": s[1], "sunset": s[3], "last_light": s[4],
                    "moonrise": rise, "moonset": sset,
                    "sky": "day" if high >= -0.833 else "twilight" if high >= -6 else "night"})
    return out


def view(now: float = NOW, *, curve=mixed, tz: str = "UTC", imperial: bool = False, provider: str = "noaa",
         state: SourceState = SourceState.FRESH, items: tuple = (), lat: float = LAT, lon: float = LON,
         days: int = 10, **over) -> SourceView:
    start = td.midnight(td.local_date(now, tz) - timedelta(days=1), tz)
    heights = [curve(start + i * STEP) for i in range(days * 86400 // STEP + 1)]
    events = td.extrema(start, STEP, heights, turn=0.02)
    k = td.FEET if imperial else 1.0
    credit = {"noaa": ("NOAA CO-OPS", "public domain", False),
              "model": ("Open-Meteo.com (model estimate)", "CC BY 4.0", True),
              "chs": ("Canadian Hydrographic Service. Not to be used for navigation.", "CHS licence", True)}[provider]
    facts = {
        "station_name": "Example Bay", "provider": provider, "unit": "ft" if imperial else "m",
        "datum": {"noaa": "MLLW", "model": "MSL", "chs": "CD"}[provider], "estimate": provider == "model", "tz": tz,
        "hour_format": "24h", "days": 7,
        "events": [{"t": int(t), "type": kind, "height": round(h * k, 3)} for t, kind, h in events],
        "curve": {"t0": start, "step": STEP, "heights": [round(h * k, 3) for h in heights]},
        "fetched": now - 3600, "sun": sun_rows(now, tz, lat, lon), "credit": credit[0], "licence": credit[1],
        "credit_required": credit[2],
        "springs_neaps": td.springs_or_neaps(
            td.local_date(now, tz), tz, {"t0": start, "step": STEP, "heights": heights}, events, "between"),
    }
    lit, waxing, phase = astro.moon_phase(now)
    facts.update(moon_phase=phase, moon_lit=round(lit * 100), moon_waxing=waxing)
    facts.update({key: v for key, v in facts["sun"][1].items() if key not in ("date", "sky") and v is not None})
    facts.update(over)
    return SourceView("tides", items, facts, _status(state, now - 30), now, tz)


def marine_view(now: float = NOW, *, swell=(1.4, 13, 285), water: float = 17.4, facing: int | None = 270,
                state: SourceState = SourceState.FRESH, last_ok: float | None = None, items: tuple = (),
                **over) -> SourceView:
    today = date.fromtimestamp(now)
    h, p, d = swell
    scale = (1.0, 1.07, 1.05, 1.14, 0.86, 1.0, 1.07)
    facts = {"place": "Example Bay", "tz": "UTC", "height_unit": "m", "temp_unit": "C", "wind_unit": "kn",
             "hour_format": "24h", "swell_height": h,
             "hourly": {key: [] for key in ("time", "wave_height", "wave_period", "wave_direction", "swell_height",
                                            "swell_period", "swell_direction", "water_temp")}, "swell_period": p, "swell_direction": d,
             "wave_height": h * 1.15, "wave_period": p - 2, "wave_direction": d, "water_temp": water, "water_temp_from": "buoy", "buoy_time": now - 12 * 60,
             "daily": {"date": [(today + timedelta(days=i)).isoformat() for i in range(7)],
                       "swell_height": [round(h * s, 2) for s in scale], "swell_period": [p, p, p + 2, p - 1, p - 1, p - 1, p + 2],
                       "swell_direction": [d, d, d - 15, d, d - 15, d, d - 15],
                       "wave_height": [h * s for s in scale], "period": [p] * 7, "direction": [d] * 7},
             "credit": "Open-Meteo.com (CC BY 4.0), NOAA NDBC", "licence": "CC BY 4.0", "credit_required": True}
    if facing is not None:
        facts["beach_facing"] = facing
    facts.update(over)
    return SourceView("surf", items, facts, _status(state, now - 60 if last_ok is None else last_ok), now, "UTC")


def weather_view(now: float = NOW, *, wind=(8, 12, 95), state: SourceState = SourceState.FRESH,
                 last_ok: float | None = None, **over) -> SourceView:
    speed, gust, direction = wind
    facts = {"temperature": 19.3, "temp_unit": "°C", "wind": speed, "wind_gust": gust, "wind_dir": direction,
             "wind_unit": "kn"}
    facts.update(over)
    return SourceView("wx", (), facts, _status(state, now - 60 if last_ok is None else last_ok), now, "UTC")


def companions(now: float = NOW, **kw) -> dict:
    return {"marine": marine_view(now), "weather": weather_view(now), **kw}


def page() -> tuple:
    """(now, options, tide view, companion views) of the normal afternoon."""
    return NOW, OPTIONS, view(), companions()


def night() -> tuple:
    return (NIGHT, OPTIONS, view(NIGHT), {"marine": marine_view(NIGHT, swell=(0.9, 11, 275), water=17.9),
                                          "weather": weather_view(NIGHT, wind=(4, 6, 80))})


def warning() -> tuple:
    """Feet and Fahrenheit, a High Surf Warning, onshore wind, the water temperature out of date."""
    alert = Item("alert/abc", "High Surf Warning", Severity.CRIT, "High Surf Warning until 6 PM Saturday",
                 labels={"kind": "alert"})
    now = WARNING
    return (now, {**OPTIONS, "units": "imperial"}, view(now, imperial=True),
            {"marine": marine_view(now, swell=(4.3, 17, 290), water=16.2, buoy_time=now - 92 * 60, items=(alert,)),
             "weather": weather_view(now, wind=(22, 31, 255))})
