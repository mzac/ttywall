"""The values of the weather scene (#599): the weather data contract (``plugins/_weather.py``) of one source (and, for
the forecast, of a second one) turned into the plain dictionaries the two styles draw (``wxdash.py``, ``wxpro.py``).

Everything is converted to the units of the design (deg C, km/h, hPa, mm, km); a source in other units is converted
here, a unit that is not known leaves the value out (None: the card shows ``---``, it never guesses). Nothing here
raises on odd values: a field that is not a finite number is missing. No I/O, no Pillow."""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from ttywall.plugins import _weather as wx

STALE_S = 600.0                       # an observation older than this is "stale"
TO_KMH = {"km/h": 1.0, "kmh": 1.0, "kph": 1.0, "m/s": 3.6, "ms": 3.6, "mph": 1.609344, "kn": 1.852, "kt": 1.852,
          "kts": 1.852, "knots": 1.852}
TO_HPA = {"hpa": 1.0, "mbar": 1.0, "mb": 1.0, "kpa": 10.0, "inhg": 33.8639, "mmhg": 1.33322, "pa": 0.01}
TO_KM = {"km": 1.0, "": 1.0, "mi": 1.609344, "m": 0.001, "nmi": 1.852}
TO_MM = {"mm": 1.0, "": 1.0, "in": 25.4, "cm": 10.0}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
ICONS = {"clear": "sun", "partly_cloudy": "partly", "cloudy": "cloudy", "fog": "cloudy", "drizzle": "rain", "rain": "rain",
         "heavy_rain": "rain", "snow": "rain", "sleet": "rain", "hail": "rain", "thunderstorm": "thunder", "windy": "wind"}
SYNODIC = 29.530588853
MOON_NAMES = ("New moon", "Waxing crescent", "First quarter", "Waxing gibbous", "Full moon", "Waning gibbous",
              "Last quarter", "Waning crescent")


def sane(v: float | None, lo: float, hi: float) -> float | None:
    """``v`` when it is a plausible reading (a value far outside is a sensor fault: missing, not drawn)."""
    return v if v is not None and lo <= v <= hi else None


def num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _unit(f: Mapping[str, Any], name: str) -> str:
    return str(f.get(name) or "").replace("°", "").strip().lower()


class Metric:
    """The facts of one source in the units of the design."""

    def __init__(self, f: Mapping[str, Any]) -> None:
        self.f = f
        self.tu, self.wu, self.pu = _unit(f, "temp_unit"), _unit(f, "wind_unit"), _unit(f, "pressure_unit")
        self.ru, self.du = _unit(f, "rain_unit"), _unit(f, "dist_unit")

    def raw(self, name: str) -> float | None:
        return num(wx.get(self.f, name))

    def t(self, v: float | None) -> float | None:
        if v is None:
            return None
        if self.tu.startswith("f"):
            v = (v - 32) * 5 / 9
        elif self.tu.startswith("k"):
            v = v - 273.15
        return sane(v, -100.0, 80.0)

    def w(self, v: float | None) -> float | None:
        k = TO_KMH.get(self.wu)
        return None if v is None or k is None else sane(v * k, 0.0, 600.0)

    def p(self, v: float | None) -> float | None:
        k = TO_HPA.get(self.pu, 1.0 if not self.pu else None)
        return None if v is None or k is None else sane(v * k, 300.0, 1200.0)

    def dp(self, v: float | None) -> float | None:
        """A pressure change (``pressure_trend``): the unit's factor without the check for an absolute pressure."""
        k = TO_HPA.get(self.pu, 1.0 if not self.pu else None)
        return None if v is None or k is None else sane(v * k, -100.0, 100.0)

    def r(self, v: float | None) -> float | None:
        k = TO_MM.get(self.ru)
        return None if v is None or k is None else sane(v * k, 0.0, 5000.0)

    def d(self, v: float | None) -> float | None:
        k = TO_KM.get(self.du)
        return None if v is None or k is None else sane(v * k, 0.0, 20000.0)

    def temp(self, name: str) -> float | None:
        return self.t(self.raw(name))

    def wind(self, name: str) -> float | None:
        return self.w(self.raw(name))

    def press(self, name: str) -> float | None:
        return self.p(self.raw(name))

    def rain(self, name: str) -> float | None:
        return self.r(self.raw(name))

    def series(self, name: str, conv: Any) -> list[float]:
        """A history list in design units; entries that are not numbers are dropped (the list stays evenly spaced only
        when nothing was dropped, so a list with a hole is not drawn)."""
        v = wx.get(self.f, name)
        if not isinstance(v, (list, tuple)) or len(v) < 2:
            return []
        out = [conv(num(x)) for x in v]
        return [x for x in out if x is not None] if all(x is not None for x in out) else []


# ---- time and place helpers ---------------------------------------------------------------------------------------


def zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def clock_text(t: float, tz: str, hour_format: str) -> str:
    dt = datetime.fromtimestamp(t, zone(tz))
    return f"{dt.hour % 12 or 12}:{dt.minute:02d}" if hour_format == "12h" else f"{dt.hour:02d}:{dt.minute:02d}"


def day_parts(t: float, tz: str) -> tuple[str, str]:
    dt = datetime.fromtimestamp(t, zone(tz))
    return dt.strftime("%A"), f"{dt.day} {dt.strftime('%B')} {dt.year}"


def moon_phase(t: float) -> tuple[float, bool, str]:
    """(lit fraction, waxing, name) at epoch ``t`` (mean synodic month from the new moon of 2000-01-06; about a day
    accurate, which is enough for a picture)."""
    age = ((t - 947182440.0) / 86400.0) % SYNODIC
    lit = (1 - math.cos(2 * math.pi * age / SYNODIC)) / 2
    return lit, age < SYNODIC / 2, MOON_NAMES[int((age / SYNODIC * 8) + 0.5) % 8]


def moon_altitude(t: float, lat: float, lon: float) -> float:
    """The moon's altitude in degrees above the horizon at epoch ``t`` (low-precision series, about 0.3 degrees)."""
    d = t / 86400.0 - 10957.5
    L = math.radians(218.316 + 13.176396 * d)
    M = math.radians(134.963 + 13.064993 * d)
    F = math.radians(93.272 + 13.229350 * d)
    elon = L + math.radians(6.289) * math.sin(M)
    elat = math.radians(5.128) * math.sin(F)
    eps = math.radians(23.439)
    ra = math.atan2(math.sin(elon) * math.cos(eps) - math.tan(elat) * math.sin(eps), math.cos(elon))
    dec = math.asin(math.sin(elat) * math.cos(eps) + math.cos(elat) * math.sin(eps) * math.sin(elon))
    gmst = math.radians((280.46061837 + 360.98564736629 * d) % 360.0)
    ha = gmst + math.radians(lon) - ra
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)))


def moon_times(lat: float, lon: float, midnight: float) -> tuple[float | None, float | None]:
    """(moonrise, moonset) as epoch seconds within the 24 hours from ``midnight`` (None when the moon does not cross
    the horizon that way in that span). Accurate to about 15 minutes, which is enough for a picture."""
    step = 600.0
    rise = sset = None
    prev = moon_altitude(midnight, lat, lon) - 0.125          # the moon's upper limb at the horizon, with refraction
    for i in range(1, 145):
        t = midnight + i * step
        cur = moon_altitude(t, lat, lon) - 0.125
        if prev < 0 <= cur and rise is None:
            rise = t - step * cur / (cur - prev)
        elif prev >= 0 > cur and sset is None:
            sset = t - step * cur / (cur - prev)
        prev = cur
    return rise, sset


def sun_minutes(lat: float | None, lon: float | None, t: float, tz: str) -> tuple[int, int, float] | None:
    """(sunrise, sunset, now) as minutes after local midnight, or None without a place or in a polar day/night."""
    if lat is None or lon is None:
        return None
    from ttywall.render.weatherwidgets import sun_times

    z = zone(tz)
    dt = datetime.fromtimestamp(t, z)
    try:
        rise, sset = sun_times(lat, lon, dt.date(), tz)
    except Exception:  # noqa: BLE001
        return None
    if rise is None or sset is None:
        return None
    mid = datetime(dt.year, dt.month, dt.day, tzinfo=z).timestamp()
    return round((rise - mid) / 60), round((sset - mid) / 60), (t - mid) / 60


def age_text(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return f"{s // 10 * 10} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h"
    return f"{s // 86400} d"


def ago_text(minutes: float) -> str:
    if minutes < 1:
        return "just now"
    if minutes < 90:
        return f"{minutes:.0f} min ago"
    if minutes < 48 * 60:
        return f"{minutes / 60:.0f} h ago"
    return f"{minutes / 1440:.0f} d ago"


def daily_rows(facts: Mapping[str, Any], m: Metric, t: float, tz: str) -> list[tuple[date, str | None, float | None, float | None, float | None]]:
    """The forecast days (date, icon, high, low, chance of rain %) in order, from the contract's ``daily``."""
    out = []
    raw = wx.get(facts, "daily")
    for r in raw if isinstance(raw, (list, tuple)) else []:
        if not isinstance(r, Mapping):
            continue
        try:
            dd = date.fromisoformat(str(r.get("date"))[:10])
        except ValueError:
            continue
        code = r.get("code")
        if isinstance(code, int) and not isinstance(code, bool):
            code = wx.condition_from_wmo(code)
        out.append((dd, ICONS.get(str(code)), m.t(num(r.get("high"))), m.t(num(r.get("low"))), num(r.get("pop"))))
    return out[:8]


def condition_of(*facts: Mapping[str, Any]) -> tuple[str, str | None]:
    """(text, icon) of the first source that has a condition."""
    for f in facts:
        code = wx.get(f, "condition_code")
        text = wx.get(f, "condition")
        if code in wx.CONDITIONS or text:
            label = str(text) if text else wx.CONDITION_LABELS.get(str(code), "")
            return label[:40], ICONS.get(str(code))
    return "", None


def _trend_per_hour(series: Sequence[float], hours: float) -> float | None:
    if len(series) < 3 or hours <= 0:
        return None
    k = max(1, round(len(series) / hours))
    return series[-1] - series[-1 - k] if len(series) > k else None


def _t24(m: Metric, fallback: list[float]) -> list[float]:
    """The temperature list of the last 24 hours when the span cut the history shorter than that."""
    return m.series("_temp24", m.t) or fallback


def _change_24h(series: Sequence[float], hours: float) -> float | None:
    return series[-1] - series[0] if len(series) >= 3 and hours >= 23 else None


def lightning(f: Mapping[str, Any], m: Metric, t: float) -> dict[str, Any]:
    n3 = sane(num(f.get("lightning_3h")), 0.0, 100000.0)
    n1 = sane(num(wx.get(f, "lightning_count")), 0.0, 100000.0)
    n, window = (n3, "3 h") if n3 is not None else (n1, "1 h")
    dist = m.d(m.raw("lightning_dist"))
    ts = num(wx.get(f, "lightning_time"))
    ago = max(0.0, (t - ts) / 60) if ts is not None else num(f.get("lightning_age"))
    ago = sane(ago, 0.0, 10 ** 7)
    return {"strikes": None if n is None else int(n), "strike_window": window, "last_km": dist, "last_ago_min": ago,
            "last_ago_s": "" if ago is None else ago_text(ago)}


def storm_alert(d: Mapping[str, Any]) -> str | None:
    """The red pill of the header (the storm look of the mockups): gale gusts and lightning close by."""
    parts = []
    g = d.get("gust")
    if g is None:
        g = d.get("wind")
    if g is not None and g >= 62:
        parts.append("GALE GUSTS")
    n, km, ago = d.get("strikes"), d.get("last_km"), d.get("last_ago_min")
    if n and km is not None and km < 10 and (ago is None or ago <= 30):
        parts.append(f"LIGHTNING {km:.0f} KM")
    return "  ·  ".join(parts) or None


# ---- style dashboard -----------------------------------------------------------------------------------------------


def _uv(v: float | None) -> float | None:
    """A negative index (a sensor offset) reads as 0; one over 30 is a fault."""
    return None if v is None or v > 30 else max(0.0, v)


# ---- the time span of the history graphs (#623) --------------------------------------------------------------------

HIST_LISTS = ("temp_history", "pressure_history", "wind_history", "wind_dir_history", "rain_history")
HIST_POINTS = 60                     # a graph never gets more points than a 24 h list of a source has today
LONG = "_long"                       # a source that keeps more history than ``history_hours`` also gives <list>_long
OBS_STRIDE = ((24, 1), (48, 2))   # the observation table (five rows): hourly up to 24 h (the look before #623), every 2 h at 48 h


def _reduce(v: list, n: int, how: str) -> list:
    """``v`` in at most ``n`` evenly spaced points: the mean of each bucket, the sum for rain, the last value for
    directions (angles do not average)."""
    if len(v) <= n:
        return v
    out: list = []
    for i in range(n):
        b = [x for x in v[i * len(v) // n:(i + 1) * len(v) // n] if x is not None]
        out.append(None if not b else b[-1] if how == "last" else sum(b) if how == "sum" else sum(b) / len(b))
    return out


def window_facts(facts: Mapping[str, Any], span: float | None) -> Mapping[str, Any]:
    """The facts with the history lists cut to the last ``span`` hours (or what the source has, which ``history_hours``
    then says; ``_span_short`` is set when that is less). A source with ``history_long_hours`` and ``<list>_long`` lists
    gives its long history; every other one its ``history_hours`` lists. No ``span``, or no known history: unchanged."""
    f = facts or {}
    if not span:
        return f
    long_h = num(f.get("history_long_hours"))
    suffix = LONG if long_h and isinstance(f.get("temp_history" + LONG), (list, tuple)) else ""
    avail = long_h if suffix else num(f.get("history_hours"))
    if not avail or avail <= 0:
        return f
    shown = float(min(span, avail))
    out = dict(f)
    for name in HIST_LISTS:
        v = f.get(name + suffix)
        if not isinstance(v, (list, tuple)) or len(v) < 2:
            if suffix:
                out.pop(name, None)       # not the short list under a long title
            continue
        k = max(2, min(len(v), round(len(v) * shown / avail)))
        how = "sum" if name == "rain_history" else "last" if name == "wind_dir_history" else "mean"
        out[name] = _reduce(list(v)[-k:], HIST_POINTS, how)
    tv = f.get("temp_history" + suffix)
    if avail >= 23 and isinstance(tv, (list, tuple)) and len(tv) >= 3:      # the 24 h change does not follow the span
        out["_temp24"] = list(tv)[-max(3, round(len(tv) * min(24.0, avail) / avail)):]
    out.pop("wind_gust_history", None)     # a 10-minute list: it does not belong under an axis of hours
    out["history_hours"] = shown
    out["_span_short"] = shown < span
    return out


def common(facts: Mapping[str, Any], fc_facts: Mapping[str, Any] | None, t: float, o: Mapping[str, Any]) -> dict[str, Any]:
    """What both styles show in the header and the cards they share."""
    f = facts or {}
    m = Metric(f)
    tz = str(o.get("tz") or "UTC")
    obs = num(wx.get(f, "observed_ts"))
    age = None if obs is None else max(0.0, t - obs)
    live = bool(f) and (age is None or age <= STALE_S) and f.get("online") is not False
    weekday, datestr = day_parts(t, tz)
    fcf = fc_facts if fc_facts is not None else f
    fm = Metric(fcf)
    days = daily_rows(fcf, fm, t, tz)
    today = datetime.fromtimestamp(t, zone(tz)).date()
    cond, icon = condition_of(f, fcf)
    d: dict[str, Any] = {
        "place": str(o.get("title") or "Weather")[:40], "clock": clock_text(t, tz, str(o.get("hour_format") or "24h")),
        "weekday": weekday, "date": datestr, "live": live, "age": age, "obs_ts": obs,
        "live_word": "Live" if live else "No data" if not f else "Stale", "condition": cond, "icon": icon,
        "temp": m.temp("temperature"), "feels": m.temp("feels_like"), "hi": m.temp("temp_high"), "lo": m.temp("temp_low"),
        "hi_t": str(wx.get(f, "temp_high_time") or "")[:5], "lo_t": str(wx.get(f, "temp_low_time") or "")[:5],
        "dew": m.temp("dew_point"), "rh": sane(num(wx.get(f, "humidity")), 0.0, 100.0),
        "press": m.press("pressure"), "uv": _uv(num(wx.get(f, "uv"))), "solar": sane(num(wx.get(f, "solar")), 0.0, 2000.0),
        "rain_today": m.rain("rain_today"), "rain_rate": m.rain("rain_rate"), "rain_yday": m.rain("rain_yesterday"),
        "rain_month": m.rain("rain_month"), "rain_year": m.rain("rain_year"),
    }
    tr = m.dp(m.raw("pressure_trend"))
    d["press_3h"] = None if tr is None or d["press"] is None else d["press"] - tr
    d["outlook"] = str(f.get("outlook") or "")[:60]
    d["uv_peak"] = str(f.get("uv_peak") or "")[:12]
    d.update(lightning(f, m, t))
    # forecast: today's entry for the header, the following days for the card
    row_today = next((r for r in days if r[0] == today), None)
    nxt = [r for r in days if r[0] > today][:5]
    d["hi_fc"] = row_today[2] if row_today else None
    d["lo_fc"] = row_today[3] if row_today else None
    d["pop_fc"] = row_today[4] if row_today else None
    if d["hi_fc"] is None and d["lo_fc"] is None and not days:
        d["hi_fc"], d["lo_fc"] = d["hi"], d["lo"]
    d["fc"] = [(WEEKDAYS[r[0].weekday()], r[1], r[2], r[3], r[4]) for r in nxt]
    d["fc_note"] = str(o.get("forecast_label") or fcf.get("forecast_credit") or "")[:24]   # a source may credit itself ("Tempest")
    # the moon always, the sun when the page names a place
    lit, waxing, name = moon_phase(t)
    d.update(moon_lit=lit, moon_waxing=waxing, moon_name=name, sunrise=None, sunset=None, now_min=None)
    sm = sun_minutes(num(o.get("latitude")), num(o.get("longitude")), t, tz)
    rise, sset = num(f.get("sunrise_ts")), num(f.get("sunset_ts"))      # a source that knows its place (weatherflow)
    if sm is None and rise is not None and sset is not None:
        z = zone(tz)
        dt = datetime.fromtimestamp(t, z)
        mid = datetime(dt.year, dt.month, dt.day, tzinfo=z).timestamp()
        sm = (round((rise - mid) / 60), round((sset - mid) / 60), (t - mid) / 60)
    if sm:
        d["sunrise"], d["sunset"], d["now_min"] = sm
    return d


def dash_data(facts: Mapping[str, Any], fc_facts: Mapping[str, Any] | None, t: float, o: Mapping[str, Any]) -> dict[str, Any]:
    f = facts or {}
    m = Metric(f)
    d = common(f, fc_facts, t, o)
    hours = float(num(f.get("history_hours")) or 6)
    d["span_short"] = bool(f.get("_span_short"))
    ts_ = m.series("temp_history", m.t)
    d.update(hist_temp=ts_, hist_press=m.series("pressure_history", m.p), hist_wind=m.series("wind_history", m.w),
             hist_gust=m.series("wind_gust_history", m.w), hist_hours=hours,
             temp_trend=_trend_per_hour(ts_, hours), temp_24h=_change_24h(_t24(m, ts_), 24.0 if f.get("_temp24") else hours))
    d["rain_hourly"] = m.series("rain_history", m.r)[-24:]
    wind, gust, lull = m.wind("wind"), m.wind("wind_gust"), m.wind("wind_lull")
    bearing = num(wx.get(f, "wind_dir"))
    calm = wind is not None and wind < 1.0
    lo = hi = None
    if bearing is not None and not calm:
        lo, hi = num(f.get("wind_dir_min")), num(f.get("wind_dir_max"))
        if lo is None or hi is None:
            from ttywall.render.wxwidgets import spread_arc

            lo, hi = spread_arc(f.get("wind_dir_hist")) or (None, None)
    period = num(wx.get(f, "wind_period"))
    avg = m.wind("wind_10min") if f.get("wind_10min") is not None else None
    d.update(wind=wind, gust=gust, lull=lull, dir=None if calm else (None if bearing is None else bearing % 360),
             dir_min=lo, dir_max=hi, avg=avg, avg_label="10-min avg" if avg is not None else "",
             wind_period=period)
    d["alert"] = storm_alert(d)
    return d


# ---- style pro -----------------------------------------------------------------------------------------------------


class _View:
    """The little of a SourceView the pro helpers read (facts, freshness, now)."""

    def __init__(self, facts: Mapping[str, Any], live: bool, age: float | None, now: float) -> None:
        from types import SimpleNamespace

        self.facts = facts
        self.status = SimpleNamespace(state=SimpleNamespace(value="fresh" if live else "stale"))
        self.age = age
        self.now = now


def _hm(ts: float, z: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, z).strftime("%H:%M")


def _rows(f: Mapping[str, Any], m: Metric, t: float, hours: float) -> list[dict[str, Any]]:
    """The hourly observation rows (``obs_history``, newest first) in design units."""
    out = []
    for r in f.get("obs_history") or []:
        if not isinstance(r, Mapping):
            continue
        ts = num(r.get("ts"))
        if ts is None or ts < t - hours * 3600 - 3600:
            continue
        out.append({"ts": ts, "time": str(r.get("time") or ""), "dew": m.t(num(r.get("dew_point"))), "temp": m.t(num(r.get("temp"))),
                    "wind": m.w(num(r.get("wind"))), "gust": m.w(num(r.get("wind_gust"))), "dir": num(r.get("wind_dir")),
                    "rain": m.r(num(r.get("rain"))), "rh": num(r.get("humidity")), "press": m.p(num(r.get("pressure"))),
                    "partial": bool(r.get("partial"))})
    return out


def pro_data(facts: Mapping[str, Any], fc_facts: Mapping[str, Any] | None, t: float, o: Mapping[str, Any]) -> dict[str, Any]:
    from ttywall.plugins import _weather_pro as WP

    f = facts or {}
    m = Metric(f)
    d = common(f, fc_facts, t, o)
    tz = str(o.get("tz") or "UTC")
    z = zone(tz)
    hours = float(num(f.get("history_hours")) or 6)
    d["span_short"] = bool(f.get("_span_short"))
    view = _View(f, bool(d["live"]), d["age"], t)
    # wind: the statistics the source has (2-min mean, 10-min gust/lull), else the contract's
    try:
        spd, direction, words, _short = WP.mean_wind(f)
    except (ValueError, TypeError):
        spd, direction, words, _short = None, None, "mean", "mean"
    spd = spd if spd is not None and math.isfinite(spd) else None
    direction = direction if direction is not None and math.isfinite(direction) else None
    mean = m.w(spd)
    gust_src = num(f.get("wind_10min_max"))
    gust = m.w(gust_src if gust_src is not None else m.raw("wind_gust"))
    lull_src = num(f.get("wind_10min_min"))
    lull = m.w(lull_src if lull_src is not None else m.raw("wind_lull"))
    calm = mean is not None and mean / 1.852 < 1
    lo, hi = num(f.get("wind_dir_min")), num(f.get("wind_dir_max"))
    warn = num(o.get("wind_warn"))
    alarm = num(o.get("wind_alarm"))
    if warn is None and num(f.get("wind_limit_warn")) is not None:
        warn = m.w(num(f.get("wind_limit_warn")))
    if alarm is None and num(f.get("wind_limit_alarm")) is not None:
        alarm = m.w(num(f.get("wind_limit_alarm")))
    warn = 50.0 if warn is None else warn
    alarm = 75.0 if alarm is None or alarm <= warn else alarm
    rows = _rows(f, m, t, hours)
    gr = [r for r in rows if r["gust"] is not None]
    gmax = max(gr, key=lambda r: r["gust"]) if gr else None
    code = wx.get(f, "pressure_tendency")
    code = int(code) if isinstance(code, (int, float)) and not isinstance(code, bool) and 0 <= code <= 8 else None
    obs = d["obs_ts"]
    d.update(
        wind=mean, wind_words=words, gust=gust, lull=lull, wind_now=m.w(num(f.get("wind_now"))),
        dir=None if calm else direction, dir_now=None, dir_min=None if calm else lo, dir_max=None if calm else hi,
        warn=warn, alarm=alarm, code=code, feels_derived=bool(f.get("feels_derived", True)),
        gust_max_s="" if gmax is None else f"{gmax['gust']:.0f} @{_hm(gmax['ts'] + 1800, z)}",
        gust_max_line="" if gmax is None else f"max G {gmax['gust']:.0f} @{_hm(gmax['ts'] + 1800, z)}  ·  bars = hourly gust",
        p_max=m.press("pressure_high"), p_min=m.press("pressure_low"),
        p_max_t=str(f.get("pressure_high_time") or ""), p_min_t=str(f.get("pressure_low_time") or ""),
        hours=hours, now=t, tzinfo=z, rows=rows, hist_temp=m.series("temp_history", m.t), hist_press=m.series("pressure_history", m.p),
        rain_total=(sum(r["rain"] for r in rows if r["rain"] is not None and r["ts"] >= t - hours * 3600) if any(r["rain"] is not None for r in rows) else None),
        strike_ts=num(wx.get(f, "lightning_time")), temp_24h=_change_24h(_t24(m, m.series("temp_history", m.t)), 24.0 if f.get("_temp24") else hours),
    )
    d["obs"] = "" if obs is None else f"obs {datetime.fromtimestamp(obs, z).strftime('%H:%M:%S')}  ·  {age_text(d['age'] or 0)} ago"
    try:            # the helpers of the text widgets take what the source gave: an odd value (inf, a string) is "no value"
        d["plot"] = WP.plot_data(view, tz) if d["live"] else None
        d["metar"] = WP.metar_text(view, tz) if d["live"] else "OBS ---"
    except (ValueError, OverflowError, TypeError, ArithmeticError):
        d["plot"], d["metar"] = None, "OBS ---"
    if d["plot"] is not None and not d["plot"].get("live", True):
        d["plot"] = None
    # the alarms of the header
    alarms = []
    if gust is not None and gust >= alarm:
        alarms.append((2, f"ALARM gust {gust:.0f} ≥ {alarm:g}"))
    elif gust is not None and gust >= warn:
        alarms.append((1, f"WARN gust {gust:.0f} ≥ {warn:g}"))
    n, km, ago = d["strikes"], d["last_km"], d["last_ago_min"]
    if n and km is not None and km < 10 and (ago is None or ago <= 15):
        alarms.append((2, f"ALARM lightning {km:.0f} km"))
    rate = d["rain_rate"]
    if rate is not None and rate >= 50:
        alarms.append((2, f"ALARM rain {rate:.0f} mm/h"))
    elif rate is not None and rate >= 7.7:
        alarms.append((1, f"WARN rain {rate:.0f} mm/h"))
    d["alarms"] = alarms
    # the hourly table: TIME WIND T Td RH QNH 3h RAIN, newest first, (text, level)
    table: list[list[tuple[str, int]]] = []
    stale0 = not d["live"]
    stride = next((n for h, n in OBS_STRIDE if hours <= h), OBS_STRIDE[-1][1])      # a longer span: one row every few hours, rain summed
    d["obs_stride"] = stride
    for i, r in enumerate(rows[::stride][:5]):
        j = i * stride
        if i == 0 and stale0:
            table.append([(r["time"] or "--:--", 0)] + [("---", -1)] * 7)
            continue
        wnd = "---" if r["wind"] is None else (f"{round(r['dir']) % 360 or 360:03d}/{r['wind']:.0f}" if r["dir"] is not None else f"VRB/{r['wind']:.0f}")
        if r["gust"] is not None:
            wnd += f"G{r['gust']:.0f}"
        glvl = 0 if r["gust"] is None else 2 if r["gust"] >= alarm else 1 if r["gust"] >= warn else 0
        p3 = rows[j + 3]["press"] if j + 3 < len(rows) else None
        chg = "---" if r["press"] is None or p3 is None else f"{r['press'] - p3:+.1f}".replace("-", "−")
        rains = [x["rain"] for x in rows[j:j + stride] if x["rain"] is not None]
        rain = sum(rains) if rains else None
        table.append([((r["time"] or "--:--") + ("*" if r["partial"] else ""), 0), (wnd, glvl),
                      (_f1(r["temp"]), 0), (_f1(r["dew"]), 0), ("---" if r["rh"] is None else f"{r['rh']:.0f}", 0),
                      (_f1(r["press"]), 0), (chg, 1 if chg != "---" and r["press"] is not None and p3 is not None and r["press"] - p3 <= -3.6 else 0),
                      (_f1(rain), 1 if stride == 1 and rain is not None and rain >= 7.7 else 0)])
    d["obs_rows"] = table
    parts = ["STATION OK" if d["live"] else "NO RECENT DATA"]
    if obs is not None:
        parts.append(f"obs {datetime.fromtimestamp(obs, z).strftime('%H:%M:%S')}, {age_text(d['age'] or 0)} ago")
    if num(f.get("battery")) is not None:
        parts.append(f"battery {num(f.get('battery')):.2f} V")
    if num(f.get("rssi")) is not None:
        hub = num(f.get("hub_rssi"))
        parts.append(f"RSSI {num(f.get('rssi')):.0f} dBm" + ("" if hub is None else f", hub {hub:.0f} dBm"))
    if f.get("sensors"):
        parts.append(f"sensors {str(f['sensors'])[:40]}")
    d["quality"] = "  ·  ".join(parts)
    d["alert"] = None
    return d


def _f1(v: float | None) -> str:
    if v is None:
        return "---"
    s = f"{v:.1f}"
    return s.replace("-", "−") if float(s) != 0 else "0.0"
