"""Open-Meteo requests and the sums of the ``garden`` source (#817): soil layers, the coming night, the water balance,
the dry hours and growing degree days. Pure functions over the decoded answers; the plugin does the requests.

All times are epochs (``timeformat=unixtime``). The daily rows of Open-Meteo give local midnight, which with the
answer's ``utc_offset_seconds`` added names the local date."""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

# (from cm, to cm, soil temperature at one depth, moisture bands with their thickness in cm)
LAYERS = (
    (0, 3, "soil_temperature_0cm", (("soil_moisture_0_to_1cm", 1), ("soil_moisture_1_to_3cm", 2))),
    (3, 9, "soil_temperature_6cm", (("soil_moisture_3_to_9cm", 6),)),
    (9, 27, "soil_temperature_18cm", (("soil_moisture_9_to_27cm", 18),)),
    (27, 81, "soil_temperature_54cm", (("soil_moisture_27_to_81cm", 54),)),
)
SOIL_LAYER = 1                  # 3-9 cm: the "soil" of the headline, temperature at 6 cm
LAYER_NAMES = tuple(f"{a}-{b}" for a, b, _, _ in LAYERS)
HOURLY = ("temperature_2m", "precipitation", "wind_speed_10m",
          *(t for _, _, t, _ in LAYERS), *(m for _, _, _, bands in LAYERS for m, _ in bands))
DAILY = ("temperature_2m_max", "temperature_2m_min", "precipitation_sum", "et0_fao_evapotranspiration", "sunrise",
         "sunset")
NIGHT_FROM, NIGHT_TO = 18, 9    # local hours of "tonight"
HOURS_AHEAD = 36
NEXT_RAIN_MM = 0.2


def num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def zone(name: Any) -> ZoneInfo:
    try:
        return ZoneInfo(str(name))
    except Exception:   # noqa: BLE001 a bad name from the answer: UTC
        return ZoneInfo("UTC")


def parse_forecast(body: Any) -> dict[str, Any]:
    """``{"tz", "offset", "hours": [(epoch, {name: value})], "days": [(date, {name: value})]}``."""
    if not isinstance(body, Mapping):
        raise ValueError("object expected")
    offset = num(body.get("utc_offset_seconds")) or 0.0
    hourly, daily = body["hourly"], body["daily"]
    hours = [(int(t), {n: num((hourly.get(n) or [])[i]) if i < len(hourly.get(n) or []) else None for n in HOURLY})
             for i, t in enumerate(hourly["time"][:1000])]
    # Open-Meteo states the rain of the hour BEFORE the time; here a row is the hour that starts at its time
    for (_, row), (_, after) in zip(hours, [*hours[1:], (0, {})]):
        row["precipitation"] = after.get("precipitation")
    days = []
    for i, t in enumerate(daily["time"][:100]):
        row = {n: num((daily.get(n) or [])[i]) if i < len(daily.get(n) or []) else None for n in DAILY}
        days.append((datetime.fromtimestamp(int(t) + offset, timezone.utc).date(), row))
    if not hours or not days:
        raise ValueError("empty answer")
    return {"tz": str(body.get("timezone") or "UTC"), "offset": offset, "hours": hours, "days": days}


def parse_archive(body: Any) -> dict[date, tuple[float, float]]:
    """``date -> (max, min)`` of an archive answer (dates as text)."""
    daily = body["daily"]
    out = {}
    for t, hi, lo in zip(daily["time"], daily["temperature_2m_max"], daily["temperature_2m_min"]):
        if num(hi) is not None and num(lo) is not None:
            out[date.fromisoformat(str(t)[:10])] = (float(hi), float(lo))
    return out


def row_at(hours: Sequence[tuple[int, Mapping[str, Any]]], now: float) -> Mapping[str, Any]:
    """The hourly row of the hour ``now`` is in."""
    found: Mapping[str, Any] = {}
    for t, row in hours:
        if t > now:
            break
        if now - t < 3600:
            found = row
    return found


def layers_of(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The four layers now; moisture in percent by volume, weighted by the thickness of the model's bands."""
    out = []
    for a, b, temp, bands in LAYERS:
        values = [(row.get(m), cm) for m, cm in bands]
        moist = None
        if all(v is not None for v, _ in values):
            moist = round(100 * sum(v * cm for v, cm in values) / sum(cm for _, cm in values), 1)
        t = row.get(temp)
        out.append({"from": a, "to": b, "temp": None if t is None else round(t, 1), "moisture": moist,
                    "temp_sensor": False, "moisture_sensor": False})
    return out


def night_of(hours: Sequence[tuple[int, Mapping[str, Any]]], now: float, tz: ZoneInfo) -> dict[str, Any]:
    """The night that is running (before 09:00) or the coming one, 18:00 to 09:00: air and ground temperature."""
    local = datetime.fromtimestamp(now, tz)
    first = local.date() - timedelta(days=1) if local.hour < NIGHT_TO else local.date()
    t0 = datetime.combine(first, time(NIGHT_FROM), tz).timestamp()
    t1 = datetime.combine(first + timedelta(days=1), time(NIGHT_TO), tz).timestamp()
    out: dict[str, Any] = {"from": int(t0), "to": int(t1)}
    for key, name, low in (("air", "temperature_2m", "low"), ("ground", "soil_temperature_0cm", "ground_low")):
        points = [[t, round(r[name], 1)] for t, r in hours if t0 <= t <= t1 and r.get(name) is not None]
        out[key] = points
        # a night with holes has no lowest value: "no frost" must not rest on half a forecast
        if len(points) >= 0.9 * ((t1 - t0) / 3600 + 1):
            at, v = min(points, key=lambda p: p[1])
            out[low], out[f"{low}_at"] = v, at
        else:
            out[low], out[f"{low}_at"] = None, None
    return out


def water_of(days: Sequence[tuple[date, Mapping[str, Any]]], today: date, count: int) -> dict[str, Any]:
    """Rain against reference evapotranspiration of the last ``count`` days, today (as forecast) included. A day that
    lacks either value counts for neither and is named missing."""
    have = {d: r for d, r in days}
    rows, rain, et0, missing = [], 0.0, 0.0, 0
    for i in range(count - 1, -1, -1):
        d = today - timedelta(days=i)
        r = have.get(d, {})
        a, b = r.get("precipitation_sum"), r.get("et0_fao_evapotranspiration")
        if a is None or b is None:
            missing += 1
            rows.append({"date": d.isoformat(), "rain": None, "et0": None})
            continue
        rain, et0 = rain + a, et0 + b
        rows.append({"date": d.isoformat(), "rain": round(a, 1), "et0": round(b, 1)})
    known = missing < count
    return {"days": rows, "count": count, "missing": missing, "rain": round(rain, 1) if known else None,
            "et0": round(et0, 1) if known else None,
            "balance": round(round(rain, 1) - round(et0, 1), 1) if known else None}


def next_rain(hours: Sequence[tuple[int, Mapping[str, Any]]], now: float) -> int | None:
    return next((t for t, r in hours if t + 3600 > now and (r.get("precipitation") or 0) >= NEXT_RAIN_MM), None)


def hours_of(data: Mapping[str, Any], now: float, max_wind: float, max_rain: float, dry_after: int) -> list[dict]:
    """The next ``HOURS_AHEAD`` hours with two answers: ``calm`` (daylight, wind and rain within the limits and no
    rain for ``dry_after`` hours after) and ``dry`` (daylight, no rain in this and the two hours before). An unknown
    value is never a yes."""
    hours = data["hours"]
    sun = [(r.get("sunrise"), r.get("sunset")) for _, r in data["days"]]
    start = next((i for i, (t, _) in enumerate(hours) if t + 3600 > now), len(hours))

    def wet(i: int) -> bool:
        v = hours[i][1].get("precipitation") if 0 <= i < len(hours) else None
        return v is None or v > max_rain

    out = []
    for i in range(start, min(start + HOURS_AHEAD, len(hours))):
        t, r = hours[i]
        rain, wind = r.get("precipitation"), r.get("wind_speed_10m")
        light = any(a is not None and b is not None and a <= t + 1800 <= b for a, b in sun)
        out.append({"t": t, "rain": None if rain is None else round(rain, 1),
                    "wind": None if wind is None else round(wind),
                    "calm": bool(light and wind is not None and wind <= max_wind
                                 and not any(wet(i + k) for k in range(dry_after + 1))),
                    "dry": bool(light and not any(wet(i - k) for k in range(3)))})
    return out


def windows_of(hours: Sequence[Mapping[str, Any]], key: str) -> list[list[int]]:
    """``[[from, to], ...]``: runs of hours that answer ``key`` with yes."""
    out: list[list[int]] = []
    for h in hours:
        if not h[key]:
            continue
        if out and out[-1][1] == h["t"]:
            out[-1][1] = h["t"] + 3600
        else:
            out.append([h["t"], h["t"] + 3600])
    return out


def degree_day(hi: float, lo: float, base: float, cap: float) -> float:
    """Degree days of one day: the mean of maximum and minimum, each held between ``base`` and ``cap``, above
    ``base``."""
    clamp = lambda v: max(base, min(cap, v))  # noqa: E731
    return (clamp(hi) + clamp(lo)) / 2 - base


def season_start(today: date, mmdd: str) -> date:
    """The start of the season ``today`` belongs to. One that starts in the second half of the year (the southern
    hemisphere, winter crops) runs over the new year; an earlier one is still to come before its date."""
    m, d = (int(x) for x in mmdd.split("-"))
    start = date(today.year, m, d)
    return date(today.year - 1, m, d) if m >= 7 and today < start else start


def cumulate(temps: Mapping[date, tuple[float, float]], start: date, days: int, base: float,
             cap: float) -> tuple[list[float], int]:
    """Running total from ``start`` over ``days`` days, and how many of them had no temperatures."""
    out, total, missing = [], 0.0, 0
    for i in range(days):
        pair = temps.get(start + timedelta(days=i))
        if pair is None:
            missing += 1
        else:
            total += degree_day(*pair, base, cap)
        out.append(round(total, 1))
    return out, missing


def lead_days(this: Sequence[float], last: Sequence[float]) -> int | None:
    """How many days earlier than last year today's total was reached (negative: later). None when there is nothing
    to compare or last year's values never get there."""
    if not this or this[-1] <= 0:
        return None
    at = next((i for i, v in enumerate(last) if v >= this[-1]), None)
    return None if at is None else at - (len(this) - 1)
