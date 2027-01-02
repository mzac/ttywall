"""weatherflow plugin: a WeatherFlow Tempest (or AIR/SKY) station from the UDP broadcasts of its hub (docs/plugins/weatherflow.md).

Read-only in the strictest way: it listens on a UDP port and never sends a packet. Only the latest values and short
histories are kept in memory (plus the daily totals, high and low, hourly observations and a coarse pressure and
temperature history in the runtime state, size-capped, so a restart keeps them; everything is computed here, locally). A station that
sends nothing for ``stale_minutes`` becomes a problem and the source goes stale; with no packet ever received the
message says the UDP broadcast probably does not reach the container (host networking).

Optional cloud API (``mode: api | both`` with a ``token``, issue #608, ``_tempest_api.py``): history backfill after a
start or a gap, the station's forecast in the weather contract's fields, and in ``api`` mode the live data over the
WebSocket instead of UDP. Still read-only: GET of five fixed paths and ``listen_*`` messages only.
"""

from __future__ import annotations

import asyncio
import logging
import time
import json
import math
from collections import deque
from datetime import date, datetime, time as dtime, timedelta, tzinfo
from typing import Any, Callable, Mapping, Sequence

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, Snapshot, SizeHints, SourceView, TermProfile
import ttywall.plugins._tempest as tp
import ttywall.plugins._tempest_api as tapi
import ttywall.plugins._weather as wx
import ttywall.plugins._weather_pro as wpro
from ttywall.render import boxunits
from ttywall.plugins._adsb import remember_home
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, V_SPARK, draw_big, fmt_age,
                                     notice, spark, zone, temp_colour)

log = logging.getLogger(__name__)

SEVERITY_DEFAULTS = {"offline": "warn", "sensor": "warn", "battery": "warn", "lightning": "warn",
                     "wind_warn": "warn", "wind_alarm": "crit"}
# wind_limit statistics (#568): the option value -> (fact it tests, words for the widget)
LIMIT_STATS = {"mean_2m": ("wind_2min", "2-min mean"), "mean_10m": ("wind_10min", "10-min mean"),
               "gust_10m": ("wind_10min_max", "10-min max gust"), "rapid_3s": ("wind_now", "3-s wind")}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
WIND_UNITS = {"ms": ("m/s", 1.0), "kmh": ("km/h", 3.6), "mph": ("mph", 2.2369363), "kn": ("kn", 1.9438445)}
DEFAULT_WIND = {"metric": "kmh", "imperial": "mph"}
PRECIP = {0: "none", 1: "rain", 2: "hail", 3: "rain+hail"}
HOURS_KEPT = 48                 # hours of observations kept in memory (the long history lists, #623)
HISTORY_MAX = 24                # the most ``history_hours`` can be (the text widgets' history)
LONG_BUCKET = 600.0             # the long history lists have one point per 10 minutes
HOUR_KEYS = ("h", "n", "t", "tn", "rh", "rhn", "w", "wn", "g", "d", "p", "rain", "uv", "s", "sn")
TREND_SPAN = 3 * 3600.0         # the pressure trend is the change over 3 hours
TREND_MIN_SPAN = 5400.0         # needs at least 90 minutes of history, scaled to 3 hours
STEADY_HPA = 1.0                # less than this over 3 hours is "steady"
RAIN_NOW_S = 15 * 60            # a rain-start event keeps the "raining" item this long
WIND_WINDOW = 600.0             # seconds of rapid wind kept for the compass and the gust sparkline
WIND_BUCKET = 30.0
SAVE_EVERY = 60.0               # seconds between saves of the plugin state (rain changes are saved at once)
ZONE_WAIT = 60.0                # seconds a start waits for the cloud station's zone before the server's zone is used
HELD_MAX = 500                  # packets kept back meanwhile (a hub sends about one every 3 s)
COARSE_STEP = 600.0             # one temperature/pressure point every 10 minutes is kept in the state
COARSE_KEPT = 310               # 51 hours of them: the 3 h tendency, the 24 h change and the 48 h graphs survive a restart
HOUR_ROWS = 48                  # hourly observation rows kept
STATE_MAX = 56_000              # bytes of serialised state; the plugin API allows 64 KiB
STRIKE_SPAN = 3 * 3600.0
STRIKE_BANDS_KM = (5.0, 10.0, 20.0, 40.0)
SEEN_NEAR = 30                  # seconds: a historic row this close to a row taken is a repeat
GAP_S = 600.0                   # a gap of more than 10 minutes between observations is backfilled
BACKFILL_S = HOURS_KEPT * 3600.0
FORECAST_EVERY = 1800.0
FORECAST_KEEP = 6 * 3600.0      # a forecast that could not be renewed for this long is no longer shown
STATIONS_EVERY = 6 * 3600.0
MAX_OTHER = 64                  # other stations' serial numbers remembered (only counted)


def new_acc() -> dict[str, Any]:
    return {"rain_yday": 0.0, "rain_month_base": 0.0, "rain_year_base": 0.0, "strikes_day": 0, "strikes_month": 0,
            "strikes_ts": 0.0, "thi": None, "tlo": None, "phi": None, "plo": None, "sun_wh": 0.0, "solar_ts": 0.0,
            "last_strike": None}


def _r(v: float | None, d: int = 1) -> float | None:
    if v is None:
        return None
    x = round(v, d)
    return 0.0 if x == 0 else x


def bucketise(points: Sequence[tuple[float, float]], t0: float, t1: float, n: int, agg: str = "mean") -> list[float]:
    """``points`` (time, value) in ``n`` equal buckets over [t0, t1): mean, max or sum; leading empty buckets are
    dropped, a gap inside is filled with the bucket before (sum: 0)."""
    if t1 <= t0 or n <= 0:
        return []
    width = (t1 - t0) / n
    buckets: list[list[float]] = [[] for _ in range(n)]
    for t, v in points:
        if t0 <= t < t1 and v is not None:
            buckets[min(n - 1, int((t - t0) / width))].append(v)
    out: list[float] = []
    last: float | None = None
    for b in buckets:
        if b:
            last = {"max": max(b), "sum": sum(b)}.get(agg, sum(b) / len(b))
            out.append(last)
        elif last is not None:
            out.append(0.0 if agg == "sum" else last)
    return out


def bucket_dirs(points: Sequence[tuple[float, float]], t0: float, t1: float, n: int) -> list[float | None]:
    """Wind directions (degrees) in ``n`` equal buckets over [t0, t1): the vector mean per bucket, None where nothing
    was heard. Always ``n`` long (``wind_dir_history`` ends now, like the other ``*_history`` lists)."""
    if t1 <= t0 or n <= 0:
        return []
    width = (t1 - t0) / n
    sums = [[0.0, 0.0] for _ in range(n)]
    for t, d in points:
        if t0 <= t < t1:
            b = sums[min(n - 1, int((t - t0) / width))]
            b[0] += math.sin(math.radians(d))
            b[1] += math.cos(math.radians(d))
    return [None if abs(x) + abs(y) < 1e-9 else round(math.degrees(math.atan2(x, y)) % 360) % 360 for x, y in sums]


class WeatherFlowPlugin(Plugin):
    api = 1
    name = "weatherflow"
    title = "WeatherFlow Tempest"
    category = "weather"
    page_scenes = ("weather", "daypicture")
    summary = "A Tempest weather station: the hub's UDP broadcasts, optionally the Tempest cloud API."
    keywords = ("weather", "tempest", "weatherflow", "wind", "rain", "lightning", "udp", "api", "forecast")
    secrets = {"token": "Tempest personal access token (tempestwx.com > Settings > Data Authorizations). Only for mode "
                        "api or both; write-only, sent only to WeatherFlow, never shown or logged"}
    provides = ("weather",)   # the weather data contract (docs/weather-contract.md)
    weather_fields = frozenset({
        "temperature", "feels_like", "dew_point", "humidity", "pressure", "pressure_station", "pressure_trend",
        "pressure_tendency", "wind", "wind_gust", "wind_lull", "wind_dir", "wind_period", "rain_rate", "rain_today",
        "rain_yesterday", "rain_month", "rain_year", "uv", "solar", "illuminance", "lightning_count", "lightning_dist",
        "lightning_time", "observed_ts", "temp_high", "temp_low", "temp_high_time", "temp_low_time", "temp_history",
        "pressure_history", "wind_history", "wind_dir_history", "rain_history", "hourly", "daily", "condition",
        "condition_code", "wind_dir_hist", "wind_dir_hist16", "wind_dir_bands", "lightning_3h", "lightning_band_edges",
        "temp_history_long", "pressure_history_long", "wind_history_long", "wind_dir_history_long", "rain_history_long",
        "history_long_hours", "lightning_bands", "strikes", "sunrise_ts", "sunset_ts", "day_length_change"})
    default_interval = 30.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "mode": {"enum": ["udp", "api", "both"], "default": "udp", "title": "Data from",
                     "description": "udp: the hub's local broadcasts (default). both: UDP live, plus the Tempest cloud for "
                                    "history after a restart and the forecast (needs the token). api: cloud only, no UDP "
                                    "(Kubernetes, another subnet, a remote site)", "x-ttywall": {"order": 0}},
            "station": {"type": "string", "maxLength": 60, "title": "Cloud station",
                        "description": "Name or id of the station when the token has several (modes api and both). Empty: "
                                       "the only one, or the one whose serial matches", "x-ttywall": {"order": 0.5}},
            "name": {"type": "string", "maxLength": 40, "title": "Station name",
                     "description": "Shown on the widgets. Empty: the serial number", "x-ttywall": {"order": 1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 50222, "title": "UDP port",
                     "description": "The hub broadcasts to 50222. Another port when a relay forwards the packets",
                     "x-ttywall": {"order": 2}},
            "bind": {"type": "string", "maxLength": 64, "default": "0.0.0.0", "title": "Bind address",
                     "description": "Address to listen on; 0.0.0.0 for every interface", "x-ttywall": {"order": 3}},
            "serials": {"type": "array", "items": {"type": "string"}, "title": "Serial numbers",
                        "description": "One per line (ST-..., AR-..., SK-... or the hub HB-...). Empty: the first hub "
                                       "heard is used",
                        "x-ttywall": {"order": 4}},
            "units": {"enum": ["metric", "imperial"], "default": "metric", "title": "Units",
                      "description": "metric: C, km/h, mm, hPa. imperial: F, mph, inch, inHg", "x-ttywall": {"order": 5}},
            "wind_unit": {"enum": ["kmh", "ms", "mph", "kn"], "title": "Wind speed unit",
                          "description": "Empty: km/h (metric) or mph (imperial)", "x-ttywall": {"order": 6}},
            "elevation": {"type": "number", "minimum": -500, "maximum": 9000, "title": "Station elevation (m)",
                          "description": "Metres above sea level; gives the sea-level pressure and its trend. Empty: "
                                         "the station pressure", "x-ttywall": {"order": 7, "unit": "m"}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "Where the day's rain total restarts at midnight and the zone of the times shown. "
                                        "Empty: the cloud station's zone (modes api and both), else the server's zone",
                         "x-ttywall": {"order": 8}},
            "latitude": {"type": "number", "minimum": -90, "maximum": 90, "title": "Latitude",
                         "description": "Degrees, north positive. With the longitude: sunrise, sunset, day length and the "
                                        "sun's height, computed here (never shown or sent anywhere). Empty: no sun facts",
                         "x-ttywall": {"order": 9, "unit": "deg"}},
            "longitude": {"type": "number", "minimum": -180, "maximum": 180, "title": "Longitude",
                          "description": "Degrees, east positive", "x-ttywall": {"order": 10, "unit": "deg"}},
            "stale_minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "default": 5, "title": "Offline after",
                              "description": "Minutes without a packet before the station is offline and the data stale",
                              "x-ttywall": {"order": 11, "unit": "min"}},
            "history_hours": {"type": "integer", "minimum": 1, "maximum": HISTORY_MAX, "default": 6,
                              "title": "History shown", "description": "Hours the history widget shows (kept in memory)",
                              "x-ttywall": {"order": 12, "unit": "h"}},
            "lightning_km": {"type": "number", "minimum": 1, "maximum": 100, "default": 10, "title": "Lightning distance",
                             "description": "A strike closer than this is a problem (km)",
                             "x-ttywall": {"order": 13, "unit": "km"}},
            "lightning_minutes": {"type": "integer", "minimum": 1, "maximum": 720, "default": 30,
                                  "title": "Lightning stays", "description": "Minutes a close strike stays a problem",
                                  "x-ttywall": {"order": 14, "unit": "min"}},
            "low_battery_v": {"type": "number", "minimum": 0, "maximum": 10, "default": 2.4, "title": "Low battery",
                              "description": "Battery voltage below this is a problem (Tempest: 2.4 V)",
                              "x-ttywall": {"order": 15, "unit": "V", "advanced": True}},
            "wind_limit": {"type": "object", "additionalProperties": False, "title": "Wind limit",
                           "description": "A warn and an alarm level on one wind statistic (a crane, a gate, an awning). "
                                          "Crossing a level is a problem, so it flashes and can be acknowledged. Levels are "
                                          "in the wind speed unit above",
                           "properties": {
                               "statistic": {"enum": list(LIMIT_STATS), "default": "gust_10m", "title": "Statistic",
                                             "description": "mean_2m, mean_10m, gust_10m (the 10-minute maximum) or rapid_3s"},
                               "warn": {"type": "number", "minimum": 0, "maximum": 500, "title": "Warn at"},
                               "alarm": {"type": "number", "minimum": 0, "maximum": 500, "title": "Alarm at"},
                               "hold": {"type": "integer", "minimum": 0, "maximum": 240, "default": 0, "title": "Hold",
                                        "description": "Minutes the wind must stay under a level before it clears",
                                        "x-ttywall": {"unit": "min"}}},
                           "x-ttywall": {"order": 15.5, "advanced": True}},
            "api_url": {"type": "string", "maxLength": 200, "default": tapi.REST_URL, "title": "Tempest REST URL",
                        "description": "Only for a relay or a test; the token is sent there", "x-ttywall": {"order": 17, "advanced": True}},
            "ws_url": {"type": "string", "maxLength": 200, "default": tapi.WS_URL, "title": "Tempest WebSocket URL",
                       "description": "Only for a relay or a test; the token is sent there", "x-ttywall": {"order": 18, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 16, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self.now = now
        self.min_gap = 1.0       # seconds between publishes (rapid wind comes every 3 s)
        self._reset()

    def _reset(self) -> None:
        self.units, self.wind_key, self.elevation, self.tzname = "metric", "kmh", None, ""
        self.tz_opt = ""                 # the timezone option
        self.tz_station = ""             # the cloud station's zone (api/both), used when the option is empty
        # packets kept back while that zone is still unknown (no day is rolled over meanwhile); None = not waiting
        self.held: deque[tuple[Mapping[str, Any], float]] | None = None
        self.wind_unit, self.wind_k, self.stale_s, self.hours, self.name_ = "km/h", 3.6, 300.0, 6, ""
        self.sev = dict(SEVERITY_DEFAULTS)
        self.port, self.low_v, self.light_km, self.light_min = 50222, 2.4, 10.0, 30
        self.limit: dict[str, Any] = {}
        self.lim_level, self.lim_since, self.lim_below = 0, 0.0, None   # wind limit state (#568)
        self.hub: str | None = None
        self.accept_serials: tuple[str, ...] = ()
        self.last_packet = 0.0           # self.now() at the last accepted packet
        self.started = 0.0
        self.packets = 0
        self.dropped = 0
        self.other: set[str] = set()
        self.latest: dict[str, Any] = {}
        self.last_obs: dict[str, Any] | None = None    # the latest value per key over obs_st/obs_air/obs_sky, as parsed
        self.obs_ts = 0.0
        self.obs_t = 0.0                 # the station's own time of the latest observation
        self.series: deque[tuple[float, float | None, float | None, float | None, float | None]] = deque(maxlen=2 * (HOURS_KEPT * 60 + 60))  # AIR + SKY: two observations a minute
        self.rain: dict[str, Any] = {"day": "", "mm": 0.0, "ts": 0.0}
        self.rain_saved: dict[str, Any] = {}
        self.lat: float | None = None
        self.lon: float | None = None
        self.acc: dict[str, Any] = new_acc()      # daily, monthly and yearly totals, high and low (metric)
        self.hourly: dict[int, dict[str, Any]] = {}   # local hour start -> sums of that hour's observations
        self.coarse: deque[tuple[float, float | None, float | None]] = deque(maxlen=COARSE_KEPT)
        self.strikes: deque[tuple[float, float | None]] = deque(maxlen=500)
        self.saved_state: dict[str, Any] = {}
        self.last_save = 0.0
        self.precip_event = 0.0
        self.strike_events: deque[float] = deque(maxlen=2000)
        self.strike_obs: deque[tuple[float, float]] = deque(maxlen=300)
        self.last_strike: tuple[float, float | None, float | None] | None = None
        self.rapid: deque[tuple[float, float, float | None]] = deque(maxlen=int(WIND_WINDOW / 2) + 20)
        self.dir_series: deque[tuple[float, float]] = deque(maxlen=2 * (HOURS_KEPT * 60 + 60))   # (time, wind direction), memory only
        self.device: dict[str, Any] = {}
        self.hubinfo: dict[str, Any] = {}
        self.dirty = False
        self.wake: asyncio.Event | None = None
        self.mode, self.station_opt = "udp", ""
        self.api: tapi.TempestApi | None = None
        self.station: dict[str, Any] = {}          # the cloud station in use (ids stay in memory)
        self.forecast: dict[str, Any] = {}
        self.forecast_ts = 0.0
        self.api_error = ""                         # the REST calls' last failure ("" = fine)
        self.ws_error = ""                          # the WebSocket's (api mode), kept apart so one does not clear the other
        self.api_ok_ts = 0.0
        self.backfilled = 0                        # rows the last backfill took
        self.seen: set[int] = set()                # 10-s slots of observations taken, to skip rows a backfill repeats
        self.restored_ts = 0.0                     # the saved state's last rain row: rows up to it were counted before the restart
        self.fillable: set[int] = set()            # hours whose row a backfill may fill (they had none), while it runs
        self.station_pos: tuple[float, float] | None = None   # the cloud station's position: memory only, sun facts only
        self.gap_from: float | None = None         # a live gap > GAP_S ended: backfill from here
        self.api_wake: asyncio.Event | None = None
        self.station_ev: asyncio.Event | None = None

    # ---- time zone and the day's rain ------------------------------------------------------------------------

    def _day(self, ts: float) -> str:
        tz: tzinfo | None = zone(self.tzname) if self.tzname else None
        return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")

    def _switch_zone(self, name: str, now: float) -> None:
        """Use the zone ``name`` from now on. The running day keeps its totals: when the saved day is today in the old
        zone it is relabelled as today in the new one, not rolled over to yesterday."""
        old_today = self._day(now)
        self.tzname = name
        if self.rain["day"] == old_today:
            self.rain["day"] = self._day(now)
        self.dirty = True

    def _zone_known(self) -> None:
        """Stop waiting for the station's zone (it is known, or the cloud failed to answer): take the held packets as
        of the time each arrived, then roll over to today."""
        if self.held is None:
            return
        held, self.held = self.held, None
        for pkt, at in held:
            self.feed(pkt, at)
        self._roll_rain(self.now())
        self.dirty = True

    def _tz(self) -> tzinfo | None:
        return zone(self.tzname) if self.tzname else None

    def _hhmm(self, ts: float | None) -> str:
        return "" if ts is None else datetime.fromtimestamp(ts, self._tz()).strftime("%H:%M")

    def _roll_rain(self, now: float) -> bool:
        """A new local day: the day's rain becomes yesterday's, the month and year totals take it in, and the day's
        high, low, strike count and sun energy start again."""
        if self.held is not None:      # the zone is not known yet: the day in the server's zone may be another one
            return False
        day = self._day(now)
        if self.rain["day"] == day:
            return False
        prev, mm, acc = self.rain["day"], float(self.rain["mm"]), self.acc
        if prev:
            same_month, same_year = prev[:7] == day[:7], prev[:4] == day[:4]
            yday = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
            acc["rain_yday"] = mm if prev == yday else 0.0
            acc["rain_month_base"] = acc["rain_month_base"] + mm if same_month else 0.0
            acc["rain_year_base"] = acc["rain_year_base"] + mm if same_year else 0.0
            if not same_month:
                acc["strikes_month"] = 0
        else:
            acc["rain_yday"] = 0.0
            acc["rain_month_base"] = acc["rain_year_base"] = 0.0
        acc.update(strikes_day=0, thi=None, tlo=None, phi=None, plo=None, sun_wh=0.0)
        self.rain = {"day": day, "mm": 0.0, "ts": self.rain.get("ts", 0.0)}
        return True

    # ---- plugin state ----------------------------------------------------------------------------------------

    def _payload(self) -> dict[str, Any]:
        hours = [self.hourly[k] for k in sorted(self.hourly)][-HOUR_ROWS:]
        out = {"v": 2, "rain": dict(self.rain), "acc": dict(self.acc), "hours": hours,
               "coarse": [list(c) for c in self.coarse]}
        if self.tz_station:
            out["tz"] = self.tz_station      # for the next start, before the cloud has answered
        while hours and len(json.dumps(out)) > STATE_MAX:      # the state is size-capped: the oldest hours go first
            hours.pop(0)
        return out

    def _save_rain(self, ctx: Context, now: float | None = None, force: bool = False) -> None:
        """Save the plugin state: at once when the rain total changed, otherwise at most once a minute."""
        now = self.now() if now is None else now
        payload = self._payload()
        if payload == self.saved_state:
            return
        same = all(payload.get(k) == self.saved_state.get(k) for k in ("rain", "tz"))
        if not force and same and now - self.last_save < SAVE_EVERY:
            return
        self.saved_state, self.last_save = payload, now
        self.rain_saved = dict(self.rain)
        ctx.save_state(payload)

    def _restore(self, saved: Any, now: float) -> None:
        """Take the saved state back; every field is checked, a bad value is skipped (a lost state starts empty)."""
        if not isinstance(saved, dict):
            return
        num = (int, float)
        if self.mode != "udp":            # udp only: the server's zone, also after an earlier cloud mode
            self.tz_station = tapi.zone_name(saved.get("tz"))
            self.tzname = self.tz_opt or self.tz_station
        r = saved.get("rain")
        if isinstance(r, dict) and isinstance(r.get("day"), str) and isinstance(r.get("mm"), num):
            rts = r.get("ts")
            self.rain = {"day": r["day"], "mm": float(r["mm"]), "ts": float(rts) if isinstance(rts, num) else 0.0}
            self.restored_ts = self.rain["ts"]
        a = saved.get("acc")
        if isinstance(a, dict):
            for k, dv in new_acc().items():
                v = a.get(k)
                if k in ("thi", "tlo", "phi", "plo", "last_strike"):
                    if isinstance(v, list) and len(v) == 2 and all(x is None or isinstance(x, num) for x in v):
                        self.acc[k] = list(v)
                elif isinstance(v, num) and not isinstance(v, bool):
                    self.acc[k] = type(dv)(v)
        hours = saved.get("hours")
        for h in hours if isinstance(hours, list) else []:
            if not (isinstance(h, dict) and isinstance(h.get("h"), num) and now - HOUR_ROWS * 3600 <= h["h"] <= now + 3600):
                continue
            row = {k: (h.get(k) if isinstance(h.get(k), num) and not isinstance(h.get(k), bool) else None) for k in HOUR_KEYS}
            for k in ("n", "tn", "rhn", "wn", "sn"):          # counts: a bad one starts at 0 (its sum goes with it)
                row[k] = int(row[k] or 0)
            for k, n in (("t", "tn"), ("rh", "rhn"), ("w", "wn"), ("s", "sn")):
                if not row[n] or row[k] is None:       # a sum without its count (or the other way) is dropped
                    row[k], row[n] = None, 0
            row["h"] = int(h["h"])
            self.hourly[row["h"]] = row
        coarse = saved.get("coarse")
        for c in coarse if isinstance(coarse, list) else []:
            if isinstance(c, list) and len(c) == 3 and isinstance(c[0], num) and c[0] <= now + 60 \
                    and all(x is None or isinstance(x, num) for x in c[1:]):
                self.coarse.append((float(c[0]), c[1], c[2]))
                self.series.append((float(c[0]), c[1], c[2], None, None))
        ls = self.acc.get("last_strike")
        if ls and ls[0]:
            self.last_strike = (float(ls[0]), ls[1], None)
        self.saved_state = self._payload()

    # ---- packets ---------------------------------------------------------------------------------------------

    def accepts(self, pkt: Mapping[str, Any]) -> bool:
        serial, hub = pkt["serial"], pkt.get("hub")
        if self.accept_serials:
            return serial in self.accept_serials or (hub is not None and hub in self.accept_serials)
        if self.hub is None:
            self.hub = hub or serial
            if self.api_wake is not None and not self.station:
                self.api_wake.set()       # the hub may tell which of the token's stations this is: ask again now
        return hub == self.hub or serial == self.hub

    def on_datagram(self, data: bytes, addr: Any = None) -> None:
        try:
            pkt = tp.parse_packet(data)
        except ValueError:
            self.dropped += 1
            return
        if not self.accepts(pkt):
            if len(self.other) < MAX_OTHER:          # anyone on the LAN can send packets: keep the set bounded
                self.other.add(pkt["serial"])
            return
        self.feed(pkt, self.now())

    def feed(self, pkt: Mapping[str, Any], now: float) -> None:
        """Take one parsed, accepted packet."""
        if self.held is not None:
            self.held.append((pkt, now))
            return
        self.packets += 1
        self.last_packet = now
        kind = pkt["type"]
        if kind in ("obs_st", "obs_air", "obs_sky"):
            self._obs(pkt, now)
        elif kind == "rapid_wind":
            # calm: the station sends direction 0, which is not "from the north"
            self.rapid.append((pkt["ts"], pkt["speed"], pkt["dir"] if pkt["speed"] > 0 else None))
        elif kind == "evt_strike":
            self.strike_events.append(pkt["ts"])
            self.strikes.append((pkt["ts"], pkt["distance"]))
            if self.last_strike is None or pkt["ts"] >= self.last_strike[0]:
                self.last_strike = (pkt["ts"], pkt["distance"], pkt["energy"])
                self.acc["last_strike"] = [pkt["ts"], pkt["distance"]]
        elif kind == "evt_precip":
            self.precip_event = max(self.precip_event, pkt["ts"])
        elif kind == "device_status":
            self.device = {k: pkt.get(k) for k in ("rssi", "hub_rssi", "uptime", "voltage", "sensor_status", "firmware")} | {"serial": pkt["serial"]}
        elif kind == "hub_status":
            self.hubinfo = {k: pkt.get(k) for k in ("rssi", "uptime", "firmware")} | {"serial": pkt["serial"]}
        self.dirty = True
        if self.wake is not None:
            self.wake.set()

    def _obs(self, pkt: Mapping[str, Any], now: float, historic: bool = False, extra: list | None = None) -> bool:
        """Take one observation. ``historic`` = from the cloud's history (no gap check; an older row that was not
        seen yet is filled into the totals and ``extra`` (series rows) instead of the latest values). True if taken."""
        ts = pkt["ts"]
        # the cloud rounds its rows to the minute, the hub's UDP rows carry their own second: a historic row within
        # SEEN_NEAR seconds of one already taken is the same observation (its rain must not count twice)
        k = int(ts // 10)
        if historic and any(b in self.seen for b in range(k - SEEN_NEAR // 10, k + SEEN_NEAR // 10 + 1)):
            return False
        self.seen.add(k)
        if len(self.seen) > 6000:
            self.seen = {x for x in self.seen if x * 10 >= now - 26 * 3600}
        if historic and extra is not None and ts <= self.restored_ts:
            self._refill(pkt, extra)       # counted before the restart: only missing hour rows and the series
            return True
        if not historic and self.obs_t and ts - self.obs_t > GAP_S and self.api is not None:
            self.gap_from = self.obs_t if self.gap_from is None else min(self.gap_from, self.obs_t)   # the cloud has the rows
            if self.api_wake is not None:
                self.api_wake.set()
        self._roll_rain(now)        # a new day first, so today's strikes, high and low count for today
        if historic and extra is not None and self.obs_t and ts < self.obs_t:
            self._fill(pkt, now, extra)
            return True
        self.last_obs = {**(self.last_obs or {}), **pkt}   # AIR + SKY alternate: keep each one's keys, else flags flap
        keys = [k for k in pkt if k not in ("type", "serial", "hub", "ts", "rain", "strike_count", "strike_dist")]
        for k in keys:
            self.latest[k] = pkt[k]
        if pkt.get("strike_count"):
            self.latest["strike_dist"] = pkt.get("strike_dist")
        self.latest["serial_obs"] = pkt["serial"]
        newer = ts > self.obs_t
        if newer:
            self.obs_t, self.obs_ts = ts, (ts if historic else now)
            if pkt.get("rain") is not None:
                self.latest["rain"] = pkt["rain"]
        if pkt.get("rain") is not None and ts > self.rain["ts"]:
            self._roll_rain(now)
            if self._day(ts) == self.rain["day"]:     # an observation from yesterday does not count for today
                self.rain["mm"] = round(self.rain["mm"] + pkt["rain"], 3)
            elif historic and self._day(ts) == self._day(now - 86400):
                self.acc["rain_yday"] = round(self.acc["rain_yday"] + pkt["rain"], 3)
            self.rain["ts"] = ts
            self._bucket(ts)["rain"] = round((self._bucket(ts).get("rain") or 0.0) + pkt["rain"], 3)
        if pkt.get("strike_count"):
            self.strike_obs.append((ts, pkt["strike_count"]))
            if ts > self.acc["strikes_ts"]:
                self.acc["strikes_ts"] = ts
                if self._day(ts) == self.rain["day"]:
                    self.acc["strikes_day"] += int(pkt["strike_count"])
                self.acc["strikes_month"] += int(pkt["strike_count"])
        if pkt.get("solar") is not None and ts > self.acc["solar_ts"]:
            self.acc["solar_ts"] = ts
            if self._day(ts) == self.rain["day"] and self._day(now) == self.rain["day"]:
                self.acc["sun_wh"] += pkt["solar"] * (self.latest.get("interval") or 1) / 60.0
        if newer:
            temp = self.latest.get("temp")
            slp = tp.sea_level(self.latest.get("pressure"), temp, self.elevation)
            self.series.append((ts, temp, slp, self.latest.get("wind_avg"), pkt.get("rain")))
            if self.latest.get("wind_avg") and self.latest.get("wind_dir") is not None:
                self.dir_series.append((ts, float(self.latest["wind_dir"]) % 360))
            if not self.coarse or ts - self.coarse[-1][0] >= COARSE_STEP:
                self.coarse.append((ts, _r(temp, 2), _r(slp, 2)))
            self._extremes(ts, temp, slp)
            self._hour(ts, temp, slp)
        return True

    def _fill(self, pkt: Mapping[str, Any], now: float, extra: list) -> None:
        """A historic row older than the newest one taken (a gap that was closed later): totals, hour rows, high
        and low take it in; the series gets it in order afterwards (``extra``)."""
        ts, rain = pkt["ts"], pkt.get("rain")
        if rain is not None:
            if self._day(ts) == self.rain["day"]:
                self.rain["mm"] = round(self.rain["mm"] + rain, 3)
            elif self._day(ts) == self._day(now - 86400):
                self.acc["rain_yday"] = round(self.acc["rain_yday"] + rain, 3)
            self._bucket(ts)["rain"] = round((self._bucket(ts).get("rain") or 0.0) + rain, 3)
        if pkt.get("strike_count"):
            self.strike_obs.append((ts, pkt["strike_count"]))
            if self._day(ts) == self.rain["day"]:
                self.acc["strikes_day"] += int(pkt["strike_count"])
            self.acc["strikes_month"] += int(pkt["strike_count"])
        temp = pkt.get("temp")
        slp = tp.sea_level(pkt.get("pressure"), temp, self.elevation)
        extra.append((ts, temp, slp, pkt.get("wind_avg"), rain))
        if pkt.get("wind_avg") and pkt.get("wind_dir") is not None:
            self.dir_series.append((ts, float(pkt["wind_dir"]) % 360))
        self._extremes(ts, temp, slp)
        self._hour(ts, temp, slp, pkt)

    def _refill(self, pkt: Mapping[str, Any], extra: list) -> None:
        """A historic row the saved state already counted (totals, high and low): it may only fill an hour row that
        was missing and add to the series. Hours that have a row are left as they are."""
        ts, rain = pkt["ts"], pkt.get("rain")
        temp = pkt.get("temp")
        slp = tp.sea_level(pkt.get("pressure"), temp, self.elevation)
        extra.append((ts, temp, slp, pkt.get("wind_avg"), rain))
        if pkt.get("wind_avg") and pkt.get("wind_dir") is not None:
            self.dir_series.append((ts, float(pkt["wind_dir"]) % 360))
        if pkt.get("strike_count"):       # memory only (lightning in the last hour), not a total
            self.strike_obs.append((ts, pkt["strike_count"]))
        if self._hour_key(ts) in self.fillable:
            self._hour(ts, temp, slp, pkt)
            if rain is not None:      # the hour's rain is not in the totals again: only in its row
                b = self._bucket(ts)
                b["rain"] = round((b.get("rain") or 0.0) + rain, 3)

    def _merge_series(self, extra: list) -> None:
        if extra:
            merged = sorted([*self.series, *extra], key=lambda r: r[0])
            self.series.clear()
            self.series.extend(merged[-(self.series.maxlen or len(merged)):])
            dirs = sorted(self.dir_series)
            self.dir_series.clear()
            self.dir_series.extend(dirs[-(self.dir_series.maxlen or len(dirs)):])

    def _extremes(self, ts: float, temp: float | None, slp: float | None) -> None:
        if self._day(ts) != self.rain["day"]:
            return
        for key, v in (("t", temp), ("p", slp)):
            if v is None:
                continue
            hi, lo = self.acc[key + "hi"], self.acc[key + "lo"]
            if hi is None or v > hi[0]:
                self.acc[key + "hi"] = [v, ts]
            if lo is None or v < lo[0]:
                self.acc[key + "lo"] = [v, ts]

    def _hour_key(self, ts: float) -> int:
        return int(datetime.fromtimestamp(ts, self._tz()).replace(minute=0, second=0, microsecond=0).timestamp())

    def _bucket(self, ts: float) -> dict[str, Any]:
        h = self._hour_key(ts)
        b = self.hourly.get(h)
        if b is None:
            b = self.hourly[h] = {k: None for k in HOUR_KEYS} | {"h": h, "n": 0, "tn": 0, "rhn": 0, "wn": 0, "sn": 0}
            while len(self.hourly) > HOUR_ROWS:
                del self.hourly[min(self.hourly)]
        return b

    def _hour(self, ts: float, temp: float | None, slp: float | None, src: Mapping[str, Any] | None = None) -> None:
        """Add the observation to its hour: sums for the means, extremes, the last value of the rest."""
        L, b = (self.latest if src is None else src), self._bucket(ts)
        b["n"] += 1
        for key, n, v in (("t", "tn", temp), ("rh", "rhn", L.get("humidity")), ("w", "wn", L.get("wind_avg")),
                          ("s", "sn", L.get("solar"))):
            if v is not None:
                b[key] = (b[key] or 0.0) + v
                b[n] += 1
        if L.get("wind_gust") is not None:
            b["g"] = max(b["g"] or 0.0, L["wind_gust"])
        if L.get("uv") is not None:
            b["uv"] = max(b["uv"] or 0.0, L["uv"])
        if slp is not None:
            b["p"] = slp
        if L.get("wind_avg") and L.get("wind_dir") is not None:
            b["d"] = L["wind_dir"]

    # ---- facts and items -------------------------------------------------------------------------------------

    def _place(self) -> tuple[float, float] | None:
        """The station's position when it is known, from the options or the cloud station."""
        return (self.lat, self.lon) if self.lat is not None and self.lon is not None else self.station_pos

    def _setup(self, ctx: Context) -> None:
        cfg = ctx.config
        self.units = cfg.get("units", "metric")
        self.wind_key = cfg.get("wind_unit") or DEFAULT_WIND[self.units]
        self.wind_unit, self.wind_k = WIND_UNITS[self.wind_key]
        self.elevation = cfg.get("elevation")
        self.tz_opt = cfg.get("timezone") or ""
        self.tzname = self.tz_opt or self.tz_station
        self.stale_s = float(cfg.get("stale_minutes", 5)) * 60
        self.hours = int(cfg.get("history_hours", 6))
        self.name_ = str(cfg.get("name") or "")
        self.sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        self.accept_serials = tuple(str(s).strip() for s in cfg.get("serials") or [] if str(s).strip())
        self.port = int(cfg.get("port", 50222))
        self.mode = str(cfg.get("mode") or "udp")
        self.station_opt = str(cfg.get("station") or "")
        self.low_v = float(cfg.get("low_battery_v", 2.4))
        self.light_km = float(cfg.get("lightning_km", 10))
        self.light_min = int(cfg.get("lightning_minutes", 30))
        wl = cfg.get("wind_limit") or {}
        self.limit = ({"stat": wl.get("statistic") or "gust_10m", "warn": wl.get("warn"), "alarm": wl.get("alarm"),
                       "hold": int(wl.get("hold") or 0)} if wl.get("warn") is not None or wl.get("alarm") is not None else {})
        self.lat = float(cfg["latitude"]) if cfg.get("latitude") is not None and cfg.get("longitude") is not None else None
        self.lon = float(cfg["longitude"]) if self.lat is not None else None

    def _t(self, c: float | None) -> float | None:
        return None if c is None else (c * 9 / 5 + 32 if self.units == "imperial" else c)

    def _p(self, hpa: float | None) -> float | None:
        return None if hpa is None else (hpa * 0.0295300 if self.units == "imperial" else hpa)

    def _w(self, ms: float | None) -> float | None:
        return None if ms is None else ms * self.wind_k

    def _rain(self, mm: float | None) -> float | None:
        return None if mm is None else (mm / 25.4 if self.units == "imperial" else mm)

    def _dist(self, km: float | None) -> float | None:
        return None if km is None else (km * 0.621371 if self.units == "imperial" else km)

    def pressure_trend(self) -> float | None:
        """hPa change over 3 hours (scaled from the history we have, at least 90 minutes of it); None before that."""
        pts = [(t, p) for t, _, p, _, _ in self.series if p is not None]
        if len(pts) < 2:
            return None
        t1, p1 = pts[-1]
        old = [x for x in pts if t1 - TREND_SPAN <= x[0] <= t1 - TREND_MIN_SPAN]
        if not old:
            return None
        t0, p0 = old[0]
        return (p1 - p0) * TREND_SPAN / (t1 - t0)

    def _at(self, idx: int, target: float, tol: float) -> float | None:
        """The history value (1 temperature, 2 sea-level pressure) nearest to ``target`` within ``tol`` seconds."""
        best: tuple[float, float] | None = None
        for row in self.series:
            v = row[idx]
            if v is not None and abs(row[0] - target) <= tol and (best is None or abs(row[0] - target) < best[0]):
                best = (abs(row[0] - target), v)
        return None if best is None else best[1]

    def _dt(self, c: float | None) -> float | None:
        """A temperature difference in the display unit."""
        return None if c is None else (c * 9 / 5 if self.units == "imperial" else c)

    def lightning_hour(self, now: float, span: float = 3600.0) -> int:
        lo = now - span
        n = sum(c for t, c in self.strike_obs if t >= lo)
        last_obs = self.obs_t
        n += sum(1 for t in self.strike_events if t >= lo and t > last_obs)
        return int(n)

    def offline(self, now: float) -> bool:
        ref = self.last_packet or self.started
        return now - ref > self.stale_s

    def facts(self, now: float) -> dict[str, Any]:
        L, f = self.latest, {}
        tu = "F" if self.units == "imperial" else "C"
        f.update(place=self.name_ or self.station.get("name") or (L.get("serial_obs") or self.hub or "Tempest"), station=L.get("serial_obs") or self.hub or "",
                 temp_unit=tu, wind_unit=self.wind_unit, rain_unit="in" if self.units == "imperial" else "mm",
                 pressure_unit="inHg" if self.units == "imperial" else "hPa", dist_unit="mi" if self.units == "imperial" else "km",
                 online=not self.offline(now), packets=self.packets, dropped=self.dropped, other_stations=len(self.other))
        t, rh, wavg = L.get("temp"), L.get("humidity"), L.get("wind_avg")
        slp = tp.sea_level(L.get("pressure"), t, self.elevation)
        trend = self.pressure_trend()
        digits = 2 if self.units == "imperial" else 1
        f.update(temperature=_r(self._t(t)), apparent=_r(self._t(tp.feels_like(t, rh, wavg))),
                 dew_point=_r(self._t(tp.dew_point(t, rh))), humidity=_r(rh, 0),
                 pressure=_r(self._p(slp), digits if self.units == "imperial" else 1),
                 pressure_station=_r(self._p(L.get("pressure")), digits if self.units == "imperial" else 1),
                 sea_level=bool(self.elevation) and L.get("pressure") is not None,
                 pressure_trend=_r(self._p(trend), 2 if self.units == "imperial" else 1) if trend is not None else None,
                 trend=("" if trend is None else "steady" if abs(trend) < STEADY_HPA else "rising" if trend > 0 else "falling"),
                 wind=_r(self._w(wavg)), wind_gust=_r(self._w(L.get("wind_gust"))), wind_lull=_r(self._w(L.get("wind_lull"))),
                 wind_dir=_r(L.get("wind_dir"), 0) if wavg else None, wind_dir_text=tp.compass(L.get("wind_dir")) if wavg else "",
                 precipitation=_r(self._rain(L.get("rain")), 2), rain_today=_r(self._rain(self.rain["mm"]), 2),
                 precip_type=PRECIP.get(int(L["precip_type"]), "none") if L.get("precip_type") is not None else "",
                 uv=_r(L.get("uv")), illuminance=_r(L.get("illuminance"), 0), solar=_r(L.get("solar"), 0),
                 battery=_r(L.get("battery") if L.get("battery") is not None else self.device.get("voltage"), 2),
                 interval=_r(L.get("interval"), 0))
        raining = (L.get("precip_type") or 0) > 0 and now - self.obs_ts < 2 * 60 * (L.get("interval") or 1) + 60
        f["raining"] = bool(raining or (self.precip_event and now - self.precip_event < RAIN_NOW_S))
        f["lightning_1h"] = self.lightning_hour(now)
        f["lightning_3h"] = self.lightning_hour(now, STRIKE_SPAN)
        if self.last_strike:
            ts, dist, _ = self.last_strike
            f.update(lightning_dist=_r(self._dist(dist)), lightning_age=int(max(0, now - ts) // 60))
        elif L.get("strike_dist"):
            f["lightning_dist"] = _r(self._dist(L["strike_dist"]))
        if self.rapid:
            ts, speed, d = self.rapid[-1]
            f.update(wind_now=_r(self._w(speed)), wind_now_dir=_r(d, 0), wind_now_text=tp.compass(d))
            pts = [(t_, s) for t_, s, _ in self.rapid]
            f["wind_gust_history"] = [_r(self._w(v), 1) for v in bucketise(pts, now - WIND_WINDOW, now, int(WIND_WINDOW / WIND_BUCKET), "max")]
            bins = [0] * 8
            for t_, s, d_ in self.rapid:
                if d_ is not None and now - t_ <= WIND_WINDOW:
                    bins[int(((d_ % 360) + 22.5) // 45) % 8] += 1
            f["wind_dir_hist"] = bins
        failed, notes, raw = tp.sensor_report(self.device.get("sensor_status") or 0, self.last_obs)
        f.update(sensor_notes=", ".join(notes), sensor_raw=f"0x{raw:x}" if raw else "", sensors=", ".join(failed) if failed else "ok", rssi=self.device.get("rssi"), hub_rssi=self.hubinfo.get("rssi") if self.hubinfo.get("rssi") is not None else self.device.get("hub_rssi"),
                 uptime=self.device.get("uptime"), hub_uptime=self.hubinfo.get("uptime"),
                 firmware=self.device.get("firmware") or "", hub_firmware=self.hubinfo.get("firmware") or "",
                 hub=self.hub or self.hubinfo.get("serial") or "", last_packet=self.last_packet or None)
        t1 = now
        t0 = t1 - self.hours * 3600
        pts = [p for p in self.series if t0 <= p[0] <= t1]
        n = min(60, max(2, self.hours * 6))
        f["temp_history"] = [_r(self._t(v)) for v in bucketise([(p[0], p[1]) for p in pts if p[1] is not None], t0, t1, n)]
        f["pressure_history"] = [_r(self._p(v), 2) for v in bucketise([(p[0], p[2]) for p in pts if p[2] is not None], t0, t1, n)]
        f["wind_history"] = [_r(self._w(v)) for v in bucketise([(p[0], p[3]) for p in pts if p[3] is not None], t0, t1, n)]
        f["wind_dir_history"] = bucket_dirs([p for p in self.dir_series if t0 <= p[0] <= t1], t0, t1, n)
        f["rain_history"] = [_r(self._rain(v), 2) for v in bucketise([(p[0], p[4]) for p in pts if p[4] is not None], t0, t1, n, "sum")]
        f["history_hours"] = self.hours
        f.update(self._long_history(now))
        f.update(self._derived(now, f))
        f.update(self._wind_limit(now, f))
        if self.obs_ts:
            f["observed_ts"] = int(self.obs_ts)
        if L.get("interval"):
            f["wind_period"] = int(L["interval"] * 60)      # seconds: the obs wind averages over the report interval (minutes)
        if self.mode != "udp":
            f.update(mode=self.mode, api_ok=not self.cloud_error, api_error=self.cloud_error or None,
                     forecast_ts=int(self.forecast_ts) or None, backfilled=self.backfilled or None)
            if self.forecast and now - self.forecast_ts <= FORECAST_KEEP:   # an old forecast is dropped, not shown
                f.update(self.forecast)
        wx.alias(f)
        f["strip"] = " ".join(x for x in (f"{f['temperature']:g}{tu}" if f["temperature"] is not None else "",
                                          f"{f['humidity']:g}%" if f["humidity"] is not None else "",
                                          f"{f['wind']:g} {self.wind_unit}" if f["wind"] is not None else "") if x)
        return {k: v for k, v in f.items() if v is not None}

    def _long_history(self, now: float) -> dict[str, Any]:
        """The history lists over the last 48 hours, one point per 10 minutes (``*_history_long``), for graphs that show
        a span longer than ``history_hours`` (#623). All lists end now and have the same length, which
        ``history_long_hours`` times the bucket tells (a start with little history gives short lists)."""
        n = int(HOURS_KEPT * 3600 / LONG_BUCKET)
        t0 = now - HOURS_KEPT * 3600
        pts = [p for p in self.series if t0 <= p[0] <= now]
        lists = {
            "temp_history": [_r(self._t(v)) for v in bucketise([(p[0], p[1]) for p in pts if p[1] is not None], t0, now, n)],
            "pressure_history": [_r(self._p(v), 2) for v in bucketise([(p[0], p[2]) for p in pts if p[2] is not None], t0, now, n)],
            "wind_history": [_r(self._w(v)) for v in bucketise([(p[0], p[3]) for p in pts if p[3] is not None], t0, now, n)],
            "wind_dir_history": bucket_dirs([p for p in self.dir_series if t0 <= p[0] <= now], t0, now, n),
            "rain_history": [_r(self._rain(v), 2) for v in bucketise([(p[0], p[4]) for p in pts if p[4] is not None], t0, now, n, "sum")]}
        keep = min((len(v) for k, v in lists.items() if k != "wind_dir_history" and v), default=0)
        if keep < 2:
            return {}
        out: dict[str, Any] = {f"{k}_long": v[-keep:] for k, v in lists.items() if v and (k != "wind_dir_history" or any(x is not None for x in v[-keep:]))}
        out["history_long_hours"] = round(keep * LONG_BUCKET / 3600, 2)
        return out

    # ---- derived facts: wind statistics, high and low, tendency, rain, lightning, sun, hourly rows ----------------

    def _wind_stats(self, now: float) -> dict[str, Any]:
        out: dict[str, Any] = {}
        w = self._w
        s10 = [(t, v, d) for t, v, d in self.rapid if now - t <= WIND_WINDOW]
        s2 = [x for x in s10 if now - x[0] <= 120]
        for name, rows in (("2min", s2), ("10min", s10)):
            if rows:
                mean = sum(v for _, v, _ in rows) / len(rows)
                out[f"wind_{name}"] = _r(w(mean))
                dirs = tp.mean_dir([(v, d) for _, v, d in rows if d is not None])
                if name == "2min":
                    out["wind_2min_dir"] = _r(dirs, 0) if mean * tp.KN_PER_MS >= 1 and dirs is not None else None   # hidden when calm
                    out["wind_2min_dir_text"] = tp.compass(out["wind_2min_dir"])
        if s10:
            out["wind_10min_max"] = _r(w(max(v for _, v, _ in s10)))
            out["wind_10min_min"] = _r(w(min(v for _, v, _ in s10)))
            mean10 = sum(v for _, v, _ in s10) / len(s10)
            dirs10 = [d for _, v, d in s10 if d is not None]
            rng = tp.dir_range(dirs10) if len(dirs10) >= 3 else None
            if rng:
                out.update(wind_dir_min=_r(rng[0], 0), wind_dir_max=_r(rng[1], 0), wind_dir_swing=_r(rng[2], 0))
                var = tp.wind_variable(mean10, rng[2])
                out["wind_variable"] = var
                out["wind_variable_text"] = tp.variable_text(mean10, *rng) if var else ""
            bins, bands = [0] * 16, [[0] * 4 for _ in range(16)]
            for _, v, d in s10:
                if d is not None:
                    i = int(((d % 360) + 11.25) // 22.5) % 16
                    bins[i] += 1
                    bands[i][tp.band_of(v)] += 1
            out.update(wind_dir_hist16=bins, wind_dir_bands=bands)
        L = self.latest
        out.update(wind_ms=_r(L.get("wind_avg"), 2), wind_gust_ms=_r(L.get("wind_gust"), 2),
                   wind_lull_ms=_r(L.get("wind_lull"), 2), beaufort=tp.beaufort(L.get("wind_avg")))
        if self.rapid:
            out["wind_now_ms"] = _r(self.rapid[-1][1], 2)
        return out

    def _pressure_stats(self, now: float) -> dict[str, Any]:
        out: dict[str, Any] = {}
        pts = [(t, p) for t, _, p, _, _ in self.series if p is not None]
        trend = self.pressure_trend()
        if trend is not None:
            out.update(pressure_trend_hpa=_r(trend, 2), trend_word=tp.tendency_word(trend))
        if pts:
            t1, p0 = pts[-1]
            p3, pm = self._at(2, t1 - TREND_SPAN, 900), self._at(2, t1 - TREND_SPAN / 2, 900)
            d = 2 if self.units == "imperial" else 1
            if p3 is not None:
                out["pressure_3h_ago"] = _r(self._p(p3), 2 if self.units == "imperial" else 1)
                out["pressure_change_3h"] = _r(self._p(p0 - p3) if self.units != "imperial" else (p0 - p3) * 0.0295300, d + 1)
            code = tp.tendency_code(p3, pm, p0)
            if code is not None:
                out["tendency_code"] = code
        for key, name in (("phi", "pressure_high"), ("plo", "pressure_low")):
            v = self.acc.get(key)
            if v:
                out[name] = _r(self._p(v[0]), 2 if self.units == "imperial" else 1)
                out[name + "_time"] = self._hhmm(v[1])
        return out

    def _temp_stats(self, now: float) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, name in (("thi", "temp_high"), ("tlo", "temp_low")):
            v = self.acc.get(key)
            if v:
                out[name] = _r(self._t(v[0]))
                out[name + "_time"] = self._hhmm(v[1])
        t = self.latest.get("temp")
        pts = [(ts, v) for ts, v, *_ in self.series if v is not None]
        if t is not None and pts:
            t1 = pts[-1][0]
            old = self._at(1, t1 - 24 * 3600, 1800)
            if old is not None:
                out["temp_change_24h"] = _r(self._dt(t - old))
            hour = self._at(1, t1 - 3600, 600)
            if hour is not None:
                out["temp_trend"] = _r(self._dt(t - hour))      # change over the last hour
        return out

    def _rain_stats(self, now: float) -> dict[str, Any]:
        L, acc, rd = self.latest, self.acc, self._rain
        out: dict[str, Any] = {"rain_yesterday": _r(rd(acc["rain_yday"]), 2),
                               "rain_month": _r(rd(acc["rain_month_base"] + self.rain["mm"]), 2),
                               "rain_year": _r(rd(acc["rain_year_base"] + self.rain["mm"]), 2)}
        if L.get("rain") is not None:
            wet = (L["rain"] or 0) > 0 and now - self.obs_ts < 2 * 60 * (L.get("interval") or 1) + 60
            rate = L["rain"] * 60.0 / (L.get("interval") or 1) if wet else 0.0
            out["rain_rate"] = _r(rd(rate), 2)                  # per hour, in rain_unit
            out["rain_rate_band"] = tp.rain_band(rate)
        cur = int(datetime.fromtimestamp(now, self._tz()).replace(minute=0, second=0, microsecond=0).timestamp())
        out["rain_hourly_24h"] = [_r(rd(self.hourly.get(cur - 3600 * i, {}).get("rain") or 0.0), 2)
                                  for i in range(23, -1, -1)]          # oldest first, the last is this hour
        out["rain_1h"] = _r(rd(sum(r[4] for r in self.series if r[4] is not None and now - 3600 <= r[0] <= now)), 2)
        return out

    def _lightning_stats(self, now: float) -> dict[str, Any]:
        d = self._dist
        recent = [(t, dist) for t, dist in self.strikes if 0 <= now - t <= STRIKE_SPAN]
        out: dict[str, Any] = {"lightning_today": self.acc["strikes_day"], "lightning_month": self.acc["strikes_month"],
                               "strikes": [[int((now - t) // 60), _r(d(dist))] for t, dist in reversed(recent)][:100],
                               "lightning_band_edges": [_r(d(e)) for e in STRIKE_BANDS_KM]}
        bands = [0] * (len(STRIKE_BANDS_KM) + 1)
        for _, dist in recent:
            if dist is not None:
                bands[sum(1 for e in STRIKE_BANDS_KM if dist >= e)] += 1
        out["lightning_bands"] = bands
        ls = self.last_strike
        if ls:
            out["lightning_last_ts"] = int(ls[0])
            out["lightning_last"] = datetime.fromtimestamp(ls[0], self._tz()).strftime("%Y-%m-%d %H:%M")
        return out

    def _sun_stats(self, now: float) -> dict[str, Any]:
        out: dict[str, Any] = {"sun_hours": _r(self.acc["sun_wh"] / 1000.0, 2)}
        lat, lon = (self.lat, self.lon) if self.lat is not None and self.lon is not None else (self.station_pos or (None, None))
        if lat is None or lon is None:
            return out
        tz = self._tz()
        day = datetime.fromtimestamp(now, tz).date()
        noon = datetime.combine(day, dtime(12), tzinfo=tz).timestamp()
        today, yday = tp.sun_times(noon, lat, lon), tp.sun_times(noon - 86400, lat, lon)
        out["sun_altitude"] = _r(tp.sun_altitude(now, lat, lon))
        out["sun_up"] = out["sun_altitude"] > -0.833
        out["solar_noon"] = self._hhmm(today["noon"])
        out["hemisphere"] = "south" if lat < 0 else "north"
        if today["rise"] is None:
            out["day_length"] = 1440 if today["polar"] == "day" else 0
            out["polar"] = today["polar"]
            return out
        length = (today["set"] - today["rise"]) / 60
        out.update(sunrise=self._hhmm(today["rise"]), sunset=self._hhmm(today["set"]), sunrise_ts=int(today["rise"]),
                   sunset_ts=int(today["set"]), day_length=int(round(length)),
                   daylight_left=int(max(0, min(length, (today["set"] - now) / 60))) if now >= today["rise"] else int(round(length)))
        if yday["rise"] is not None:
            out["day_length_change"] = _r(length - (yday["set"] - yday["rise"]) / 60)
        return out

    def _hour_rows(self, now: float) -> list[dict[str, Any]]:
        """Hourly observations, newest first (the first one is the hour in progress)."""
        out: list[dict[str, Any]] = []
        cur = int(datetime.fromtimestamp(now, self._tz()).replace(minute=0, second=0, microsecond=0).timestamp())
        for h in sorted((h for h in self.hourly if cur - (HOURS_KEPT - 1) * 3600 <= h <= cur), reverse=True):   # the last 48 hours
            b = self.hourly[h]
            t = b["t"] / b["tn"] if b.get("tn") else None
            rh = b["rh"] / b["rhn"] if b.get("rhn") else None
            out.append({k: v for k, v in {
                "time": self._hhmm(h), "ts": h, "partial": h >= cur, "temp": _r(self._t(t)),
                "dew_point": _r(self._t(tp.dew_point(t, rh))), "humidity": _r(rh, 0),
                "pressure": _r(self._p(b.get("p")), 2 if self.units == "imperial" else 1),
                "wind": _r(self._w(b["w"] / b["wn"])) if b.get("wn") else None,
                "wind_gust": _r(self._w(b.get("g"))), "wind_dir": _r(b.get("d"), 0),
                "rain": _r(self._rain(b.get("rain")), 2), "uv": _r(b.get("uv")),
                "solar": _r(b["s"] / b["sn"], 0) if b.get("sn") else None}.items() if v is not None})
        return out

    def _wind_limit(self, now: float, f: Mapping[str, Any]) -> dict[str, Any]:
        """Level (0 ok, 1 warn, 2 alarm) of the configured statistic against its limits, with the ``hold`` (#568).
        A level rises at once and falls only after the value stayed below it for ``hold`` minutes."""
        lim = self.limit
        if not lim:
            return {}
        fact, label = LIMIT_STATS[lim["stat"]]
        v = f.get(fact)
        warn, alarm = lim["warn"], lim["alarm"]
        if v is not None:
            raw = 2 if alarm is not None and v >= alarm else 1 if warn is not None and v >= warn else 0
            if not self.lim_since:
                self.lim_since = now
            if raw > self.lim_level or (raw < self.lim_level and lim["hold"] <= 0):
                self.lim_level, self.lim_since, self.lim_below = raw, now, None
            elif raw < self.lim_level:
                self.lim_below = self.lim_below or now
                if now - self.lim_below >= lim["hold"] * 60:
                    self.lim_level, self.lim_since, self.lim_below = raw, now, None
            else:
                self.lim_below = None
        out: dict[str, Any] = {"wind_limit_stat": lim["stat"], "wind_limit_label": label, "wind_limit_level": self.lim_level,
                               "wind_limit_value": v, "wind_limit_warn": warn, "wind_limit_alarm": alarm,
                               "wind_limit_hold": lim["hold"]}
        if self.lim_since:
            out["wind_limit_since"] = self._hhmm(self.lim_since)
        return out

    def _derived(self, now: float, f: Mapping[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for part in (self._wind_stats, self._pressure_stats, self._temp_stats, self._rain_stats, self._lightning_stats,
                     self._sun_stats):
            out.update(part(now))
        rows = self._hour_rows(now)
        if rows:
            out["obs_history"] = rows
        month = datetime.fromtimestamp(now, self._tz()).month
        out["month"] = month
        return out

    def items(self, now: float, facts: Mapping[str, Any]) -> list[Item]:
        sev = {k: Severity.parse(v) for k, v in self.sev.items()}
        name = str(facts["place"])
        out: list[Item] = []
        if self.offline(now):
            if self.mode == "api":
                detail = (f"no data from the Tempest cloud for {int((now - (self.last_packet or self.started)) // 60)} min"
                          + (f": {self.cloud_error}" if self.cloud_error else ""))
            elif self.packets == 0:
                detail = (f"no packets received on UDP {self.port}; the hub broadcasts to the local network, "
                          f"so a container needs host networking")
            else:
                detail = f"no packets for {int((now - self.last_packet) // 60)} min"
            out.append(Item("station", name, sev["offline"], detail, labels={"kind": "weather"}))
        else:
            out.append(Item("station", name, Severity.OK, "receiving", labels={"kind": "weather"}))
        low = self.low_v
        v = facts.get("battery")
        if v is not None and v < low:
            out.append(Item("battery", f"{name} battery", sev["battery"], f"{v:.2f} V", labels={"kind": "battery"}))
        for what in tp.sensor_report(self.device.get("sensor_status") or 0, self.last_obs)[0]:
            out.append(Item(f"sensor/{what}", f"{name} {what}", sev["sensor"],
                            "reported by the station, no value in the last observation" if what != "power booster depleted"
                            else "reported by the station", labels={"kind": "sensor"}))
        if self.last_strike and self.last_strike[1] is not None:
            ts, dist, _ = self.last_strike
            if dist < self.light_km and now - ts <= self.light_min * 60:   # the hub's clock may run ahead of ours
                out.append(Item("lightning", f"{name} lightning", sev["lightning"],
                                f"{facts.get('lightning_dist'):g} {facts['dist_unit']}, {int(max(0, now - ts) // 60)} min ago",
                                labels={"kind": "lightning"}))
        lvl = facts.get("wind_limit_level")
        lvl, val = facts.get("wind_limit_level"), facts.get("wind_limit_value")
        if lvl is not None and (val is not None or lvl):
            thr = facts.get("wind_limit_alarm" if lvl == 2 else "wind_limit_warn")
            detail = (f"{facts['wind_limit_label']} {'---' if val is None else format(val, 'g')} {facts['wind_unit']} "
                      + (("under the limits" if not lvl else f">= {thr:g}" if thr is not None else "over the limit")
                         + (f", since {facts['wind_limit_since']}" if lvl and facts.get("wind_limit_since") else "")))
            sv = Severity.OK if lvl == 0 else sev["wind_alarm" if lvl == 2 else "wind_warn"]
            out.append(Item("wind_limit", f"{name} wind limit", sv, detail, labels={"kind": "wind"}))
        if self.cloud_error:
            out.append(Item("cloud", f"{name} Tempest cloud", Severity.INFO, self.cloud_error[:120], labels={"kind": "weather"}))
        if facts.get("raining"):
            out.append(Item("rain", f"{name} rain", Severity.INFO, "raining", labels={"kind": "rain"}))
        return out

    def snapshot(self, now: float) -> Snapshot:
        facts = self.facts(now)
        return Snapshot(items=self.items(now, facts), facts=facts)

    # ---- run -------------------------------------------------------------------------------------------------

    # ---- the cloud API (modes api and both) -----------------------------------------------------------------

    @property
    def cloud_error(self) -> str:
        return self.api_error or self.ws_error

    def _api_note(self, text: str, ws: bool = False) -> None:
        if ws:
            self.ws_error = text
        else:
            self.api_error = text
        self.dirty = True
        if self.wake is not None:
            self.wake.set()

    async def _discover(self) -> None:
        assert self.api is not None
        body = await self.api.get("/stations")
        hub = (self.hub,) if self.hub else ()
        self.station = tapi.pick_station(body, self.station_opt, (*self.accept_serials, *hub))
        pos = self.station.pop("pos", None)      # the position stays out of everything but the sun facts
        self.station_pos = pos if isinstance(pos, tuple) else None
        tzs = self.station.pop("tz", "") or ""
        if tzs and tzs != self.tz_station:
            self.tz_station = tzs
            if not self.tz_opt:
                if self.held is not None:      # nothing was rolled or counted yet: no running day to relabel
                    self.tzname = tzs
                else:
                    self._switch_zone(tzs, self.now())
        self._zone_known()
        if self.station_ev is not None:
            self.station_ev.set()

    async def _backfill(self, now: float, frm: float | None) -> int:
        """Observations from ``frm`` (default: the saved state's last rain row, at most 24 h back) to now, through the
        normal path as historic rows (no events, no problems; rows already taken are skipped)."""
        assert self.api is not None
        since = frm if frm is not None else self.restored_ts or None
        start = max(now - BACKFILL_S, since + 1 if since is not None else 0)
        # hour rows missing in the last 24 h (a state from before the hourly rows, a long outage): ask for the whole window
        want = {self._hour_key(t) for t in range(int(now - BACKFILL_S), int(now) + 1, 3600)}
        self.fillable = want - set(self.hourly)
        if self.fillable:
            start = min(start, now - BACKFILL_S)
        if now - start < 60:
            return 0
        body = await self.api.get(f"/observations/device/{self.station['device_id']}", time_start=int(start), time_end=int(now))
        rows = [r for r in body.get("obs") or [] if isinstance(r, list) and r and isinstance(r[0], (int, float))]
        extra: list[Any] = []
        n = 0
        for row in sorted(rows, key=lambda r: r[0]):
            try:
                pkt = tp.parse_doc({"type": "obs_st", "serial_number": self.station.get("serial") or "ST-API",
                                    "hub_sn": None, "obs": [row]})
            except ValueError:
                continue
            n += bool(self._obs(pkt, now, historic=True, extra=extra))
        self._merge_series(extra)
        self.fillable = set()
        self.backfilled += n
        return n

    async def _forecast(self, now: float) -> None:
        assert self.api is not None
        body = await self.api.get("/better_forecast", station_id=self.station["id"], **tapi.FORECAST_UNITS)
        self.forecast = tapi.forecast_facts(body, lambda c: self._t(c))
        self.forecast_ts = now

    async def _api_loop(self) -> None:
        """Discovery every 6 h, backfill at the start and after a gap, the forecast every 30 min. A failure that is
        not an AuthError is shown (``api_error``) and retried with back-off; an AuthError ends the source."""
        assert self.api is not None and self.api_wake is not None
        next_st = next_fc = 0.0
        first, delay = True, 30.0
        while True:
            now = self.now()
            try:
                if not self.station or now >= next_st:
                    await self._discover()
                    next_st = now + STATIONS_EVERY
                if first or self.gap_from is not None:
                    frm, self.gap_from = self.gap_from, None
                    try:
                        await self._backfill(now, frm)
                    except BaseException:
                        self.gap_from = frm if frm is not None else self.gap_from
                        raise
                    first = False
                if now >= next_fc:
                    await self._forecast(now)
                    next_fc = now + FORECAST_EVERY
                self.api_ok_ts, delay = now, 30.0
                if self.api_error:
                    self._api_note("")
                self.dirty = True
                if self.wake is not None:
                    self.wake.set()
            except (AuthError, asyncio.CancelledError):
                raise
            except Exception as e:
                msg = self.api.clean(str(e) or type(e).__name__)[:120]
                log.warning("tempest cloud API: %s", msg)
                # no answer: the server's zone has to do. Several stations and no hub heard yet is no failure: the
                # first packet picks the station (at most ZONE_WAIT, see run)
                if not (self.mode == "both" and self.hub is None and isinstance(e, ValueError)):
                    self._zone_known()
                self._api_note(msg)
                delay = min(delay * 2, 300.0)
            try:
                await asyncio.wait_for(self.api_wake.wait(), timeout=delay if self.api_error else 10.0)
            except asyncio.TimeoutError:
                pass
            self.api_wake.clear()

    def _ws_message(self, doc: Any) -> None:
        if not isinstance(doc, dict) or doc.get("type") not in ("obs_st", "rapid_wind", "evt_strike", "evt_precip"):
            return
        try:
            pkt = tp.parse_doc({**doc, "serial_number": self.station.get("serial") or "ST-API", "hub_sn": None})
        except ValueError:
            self.dropped += 1
            return
        self.feed(pkt, self.now())

    async def _ws_loop(self) -> None:
        """Live data in ``api`` mode: listen_start + listen_rapid_start, reconnect with back-off (a gap is backfilled)."""
        assert self.api is not None and self.station_ev is not None
        delay = 5.0
        while True:
            await self.station_ev.wait()
            ws = None
            try:
                ws = await self.api.ws_connect()
                dev = self.station["device_id"]
                await self.api.ws_send(ws, {"type": "listen_start", "device_id": dev, "id": "ttywall-obs"})
                await self.api.ws_send(ws, {"type": "listen_rapid_start", "device_id": dev, "id": "ttywall-rapid"})
                if self.obs_t and self.now() - self.obs_t > 120 and self.api_wake is not None:
                    self.gap_from = self.obs_t if self.gap_from is None else min(self.gap_from, self.obs_t)
                    self.api_wake.set()
                while True:
                    msg = await ws.receive(timeout=120)
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        delay = 5.0
                        if self.ws_error:
                            self._api_note("", ws=True)
                        try:
                            self._ws_message(json.loads(msg.data))
                        except ValueError:
                            self.dropped += 1
                    elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED,
                                      aiohttp.WSMsgType.ERROR):
                        raise ConnectionError("the Tempest WebSocket closed")
            except (AuthError, asyncio.CancelledError):
                raise
            except Exception as e:
                msg_ = self.api.clean(str(e) or type(e).__name__)[:120]
                log.warning("tempest WebSocket: %s", msg_)
                self._api_note(msg_, ws=True)
            finally:
                if ws is not None:
                    try:
                        await ws.close()
                    except Exception:
                        pass
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300.0)

    # ---- run -------------------------------------------------------------------------------------------------

    async def run(self, ctx: Context) -> None:
        self._reset()
        self._setup(ctx)
        cfg = ctx.config
        if self.mode != "udp":
            self.api = tapi.TempestApi(ctx, ctx.secret("token", required=True) or "", str(cfg.get("api_url") or tapi.REST_URL),
                                       str(cfg.get("ws_url") or tapi.WS_URL))
        now = self.now()
        self.started = now
        self._restore(ctx.load_state(), now)
        if self.api is not None and not self.tzname:      # the station's zone first, then the day (#916)
            self.held = deque(maxlen=HELD_MAX)
        self._roll_rain(now)
        self.saved_state = {}
        self.rain_saved = dict(self.rain)
        self.wake = asyncio.Event()
        self.api_wake, self.station_ev = asyncio.Event(), asyncio.Event()
        listener = await tp.listen(str(cfg.get("bind", "0.0.0.0")), self.port, self.on_datagram) if self.mode != "api" else None
        tasks: list[asyncio.Task] = []
        if self.api is not None:
            tasks.append(asyncio.create_task(self._api_loop()))
            if self.mode == "api":
                tasks.append(asyncio.create_task(self._ws_loop()))
        try:
            remember_home(ctx.id, self._place())   # process memory only (#827)
            ctx.publish(self.snapshot(now))
            last_pub = last_alive = now
            was_offline = False
            while True:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                self.wake.clear()
                for t in tasks:
                    if t.done():
                        t.result()             # an AuthError (or a bug) ends the source: the runtime restarts it
                now = self.now()
                if self.held is not None and now - self.started > ZONE_WAIT:
                    self._zone_known()
                if self._roll_rain(now):
                    self.dirty = True
                off = self.offline(now)
                if off:
                    if self.mode == "api":
                        msg = f"no data from the Tempest cloud for {int((now - (self.last_packet or self.started)) // 60)} min"
                    else:
                        msg = (f"no packets for {int((now - (self.last_packet or self.started)) // 60)} min"
                               if self.packets else f"no packets received on UDP {self.port} (does the broadcast reach this host?)")
                    ctx.set_status("stale", msg)
                if (self.dirty and now - last_pub >= self.min_gap) or off != was_offline:
                    self.dirty = False
                    last_pub = now
                    was_offline = off
                    self._save_rain(ctx, now)
                    remember_home(ctx.id, self._place())   # process memory only (#827)
                    ctx.publish(self.snapshot(now))
                if not off and now - last_alive >= ctx.interval / 2:
                    last_alive = now
                    ctx.set_status("fresh")
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if listener is not None:
                listener.close()
            self._save_rain(ctx, force=True)

    async def test(self, ctx: Context) -> str:
        parts: list[str] = []
        if str(ctx.config.get("mode") or "udp") != "udp":
            api = tapi.TempestApi(ctx, ctx.secret("token", required=True) or "", str(ctx.config.get("api_url") or tapi.REST_URL),
                                  str(ctx.config.get("ws_url") or tapi.WS_URL))
            try:
                st = tapi.pick_station(await api.get("/stations"), str(ctx.config.get("station") or ""),
                                       tuple(str(x) for x in ctx.config.get("serials") or []))
            except ValueError as e:
                raise ConnectionError(api.clean(e)) from None
            parts.append(f"Tempest cloud: station {st['name'] or 'found'} with a Tempest device")
            if ctx.config.get("mode") == "api":
                return parts[0]
        port = int(ctx.config.get("port", 50222))
        got: list[bytes] = []
        listener = await tp.listen(str(ctx.config.get("bind", "0.0.0.0")), port, lambda d, a: got.append(d))
        try:
            end = time.monotonic() + 8
            while time.monotonic() < end and not any(_ok(d) for d in got):
                await asyncio.sleep(0.2)
        finally:
            listener.close()
        if not any(_ok(d) for d in got):
            raise ConnectionError(f"no Tempest packet within 8 s on UDP {port}; check host networking (docs/plugins/weatherflow.md)")
        parts.append(f"receiving Tempest packets on UDP {port}")
        return "; ".join(parts)


def _ok(data: bytes) -> bool:
    try:
        tp.parse_packet(data)
        return True
    except ValueError:
        return False


# ---- widgets -----------------------------------------------------------------------------------------------------


def _n(v: Any, d: int = 1, unit: str = "") -> str:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return "-"
    s = f"{v:.{d}f}"
    return ("0" + s[2:] if s.startswith("-0") and float(s) == 0 else s) + unit


def _put(canvas: Canvas, x: int, y: int, parts: Sequence[tuple[str, int, bool]]) -> None:
    if y >= canvas.h:
        return
    for text, fg, bold in parts:
        if x >= canvas.w:
            break
        x += canvas.text_ellipsis(x, y, text, canvas.w - x, fg, bold=bold)


def _stale_line(view: SourceView, f: Mapping[str, Any]) -> list[tuple[str, int, bool]]:
    if f.get("online") is False:
        return [("station offline", C_RED, True)]
    if view.status.state.value != "fresh" and view.age is not None:
        return [(f"data {fmt_age(view.age)} old", C_GREY, False)]
    return []


class NowWidget:
    """Big temperature, feels like, humidity, pressure and trend, wind, rain today, UV, lightning."""

    unit_quantities = ("temp", "wind", "press", "rain", "dist")
    options_schema = {"type": "object", "properties": {**boxunits.unit_options(*unit_quantities)}}
    size_hints = SizeHints((40, 7), (70, 10), (120, 22), "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "temperature" not in f and "wind_now" not in f and "pressure" not in f:
            notice(canvas, view, "waiting for packets" + ("" if f.get("online", True) else " (none yet, check host networking)"))
            return
        tu, wu = f.get("temp_unit", "C"), f.get("wind_unit", "")
        lines: list[list[tuple[str, int, bool]]] = []
        warm = temp_colour(f.get("temperature"), tu)
        feels_like = wx.get(f, "feels_like")
        feels = [("feels ", C_DIM, False), (_n(feels_like, 1, tu), temp_colour(feels_like, tu), False)]
        big = None
        left = 0
        if canvas.w >= 56 and canvas.h >= 7 and "temperature" in f:
            big = draw_big(canvas, 0, 1, _n(f["temperature"], 0), warm, canvas.w // 2 - 2, canvas.h - 1)
        if big:
            left = big[0] + 2
            lines.append(feels)
        else:
            lines.append([(_n(f.get("temperature"), 1, tu), warm, True), ("  ", C_DIM, False), *feels])
        lines.append([("humidity ", C_DIM, False), (_n(f.get("humidity"), 0, "%"), C_WHITE, False),
                      ("  dew ", C_DIM, False), (_n(f.get("dew_point"), 1, tu), C_WHITE, False)])
        pu = f.get("pressure_unit", "")
        trend = f.get("trend", "")
        arrow = {"rising": "^", "falling": "v", "steady": "="}.get(trend, "")
        pline = [("pressure ", C_DIM, False), (_n(f.get("pressure"), 2 if pu == "inHg" else 0, " " + pu), C_WHITE, False)]
        if arrow:
            pline.append((f" {arrow} {trend}", C_CYAN if trend != "falling" else C_YELLOW, False))
        lines.append(pline)
        wind = [("wind ", C_DIM, False), (f"{_n(f.get('wind_now', f.get('wind')), 1)} {wu} {f.get('wind_now_text', f.get('wind_dir_text', ''))}".rstrip(), C_WHITE, False)]
        if f.get("wind_gust") is not None:
            wind.append((f"  gust {_n(f['wind_gust'], 1)}", C_DIM, False))
        lines.append(wind)
        rain = [("rain today ", C_DIM, False), (_n(f.get("rain_today"), 2 if f.get("rain_unit") == "in" else 1, " " + f.get("rain_unit", "")), C_WHITE, False)]
        if f.get("raining"):
            rain.append(("  raining", C_CYAN, True))
        if f.get("uv") is not None:
            rain.append((f"  UV {_n(f['uv'], 0)}", C_YELLOW if f["uv"] >= 6 else C_WHITE, False))
        lines.append(rain)
        n1 = f.get("lightning_1h", 0)
        if n1:
            d = f.get("lightning_dist")
            lines.append([("lightning ", C_DIM, False), (f"{n1} in the last hour", C_YELLOW, False),
                          (f", last {_n(d, 0, ' ' + f.get('dist_unit', ''))}" if d is not None else "", C_WHITE, False)])
        else:
            lines.append([("lightning ", C_DIM, False), ("none in the last hour", C_GREY, False)])
        extra = _stale_line(view, f)
        if extra:
            lines.append(extra)
        top = 0
        if big is None and "place" in f and canvas.h > len(lines) + 1:
            _put(canvas, 0, 0, [(str(f["place"]), C_DIM, False)])
            top = 1
        elif big is not None:
            _put(canvas, left, 0, [(str(f["place"]), C_DIM, False)])
            top = 1
        for i, parts in enumerate(lines):
            _put(canvas, left, top + i, parts)


COMPASS_ART = ("  N  ", "     ", "W + E", "     ", "  S  ")
_OFF = {0: (0, -1), 1: (1, -1), 2: (1, 0), 3: (1, 1), 4: (0, 1), 5: (-1, 1), 6: (-1, 0), 7: (-1, -1)}


def draw_compass(canvas: Canvas, x: int, y: int, deg: float | None) -> None:
    """A 7x5 compass; the marker sits on the side the wind comes from."""
    for dx, dy, ch in ((3, 0, "N"), (6, 2, "E"), (3, 4, "S"), (0, 2, "W")):
        canvas.text_ellipsis(x + dx, y + dy, ch, 1, C_DIM)
    canvas.text_ellipsis(x + 3, y + 2, "+", 1, C_DIM)
    if deg is not None:
        ox, oy = _OFF[int(((deg % 360) + 22.5) // 45) % 8]
        canvas.text_ellipsis(x + 3 + 2 * ox, y + 2 + oy, "@", 1, C_YELLOW, bold=True)


class WindWidget:
    """Live wind: compass, speed, gust and lull, 10-minute gust sparkline and direction histogram."""

    unit_quantities = ("wind",)
    options_schema = {"type": "object", "properties": {**boxunits.unit_options(*unit_quantities)}}
    size_hints = SizeHints((36, 5), (50, 7), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "wind_now" not in f and "wind" not in f:
            notice(canvas, view, "waiting for packets")
            return
        wu = f.get("wind_unit", "")
        deg = f.get("wind_now_dir", f.get("wind_dir"))
        x = 0
        if canvas.w >= 30 and canvas.h >= 5:
            draw_compass(canvas, 0, 0, deg)
            x = 9
        txt = f.get("wind_now_text", f.get("wind_dir_text", ""))
        speed = f.get("wind_now", f.get("wind"))
        _put(canvas, x, 0, [(_n(speed, 1), C_WHITE, True), (f" {wu} {txt}", C_WHITE, False),
                            (f" ({_n(deg, 0)} deg)" if deg is not None else "", C_DIM, False)])
        _put(canvas, x, 1, [("gust ", C_DIM, False), (_n(f.get("wind_gust"), 1), C_WHITE, False), ("  lull ", C_DIM, False),
                            (_n(f.get("wind_lull"), 1), C_WHITE, False), ("  avg ", C_DIM, False), (_n(f.get("wind"), 1), C_WHITE, False)])
        hist = f.get("wind_gust_history") or []
        if canvas.h > 2:
            w = canvas.w - x
            label = "10 min "
            _put(canvas, x, 2, [(label, C_DIM, False)])
            spark(canvas, x + len(label), 2, max(0, w - len(label)), hist, V_SPARK, unit=wu, min_span=2.0)
        bins = f.get("wind_dir_hist") or []
        if canvas.h > 4 and len(bins) == 8 and sum(bins):
            mx = max(bins)
            levels = canvas.glyphs.spark
            names = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
            for i, (nm, b) in enumerate(zip(names, bins)):
                cx = x + i * 3
                if cx + 2 > canvas.w:
                    break
                canvas.text_ellipsis(cx, 3, nm, 3, C_DIM)
                canvas.text_ellipsis(cx, 4, levels[int(b / mx * (len(levels) - 1) + 0.5)] if b else " ", 1, V_SPARK)
        extra = _stale_line(view, f)
        if extra:
            _put(canvas, x, min(canvas.h - 1, 5), extra)


class HistoryWidget:
    """Sparklines of temperature, pressure, wind and rain over the last hours (kept in memory)."""

    unit_quantities = ("temp", "press", "wind", "rain")
    options_schema = {"type": "object", "properties": {**boxunits.unit_options(*unit_quantities)}}
    size_hints = SizeHints((40, 4), (70, 6), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "temp_history" not in f:
            notice(canvas, view, "waiting for packets")
            return
        hours = f.get("history_hours", 6)
        _put(canvas, 0, 0, [(f"last {hours} h", C_DIM, False)] + _stale_line(view, f)[:1])
        rows = (("temp", f.get("temp_history"), f.get("temp_unit", ""), f.get("temperature"), 1),
                ("pressure", f.get("pressure_history"), f.get("pressure_unit", ""), f.get("pressure"), 0),
                ("wind", f.get("wind_history"), f.get("wind_unit", ""), f.get("wind"), 1),
                ("rain", f.get("rain_history"), f.get("rain_unit", ""), f.get("rain_today"), 1))
        for i, (label, hist, unit, now_v, d) in enumerate(rows):
            y = 1 + i
            if y >= canvas.h:
                break
            lw = 9
            canvas.text_ellipsis(0, y, label, lw, C_DIM)
            val = _n(now_v, 2 if unit in ("inHg", "in") else d, unit if unit in ("C", "F", "%") else "")
            canvas.text_ellipsis(lw, y, val, 8, C_WHITE, bold=True)
            sx = lw + 9
            if label == "rain":
                _rain_spark(canvas, sx, y, canvas.w - sx, hist or [], 0.02 if unit == "in" else 0.5)
            else:
                spark(canvas, sx, y, canvas.w - sx, hist or [], V_SPARK, unit=unit)


def _rain_spark(canvas: Canvas, x: int, y: int, w: int, values: Sequence[float], full: float) -> None:
    """Rain sums from zero: a dry bucket is the lowest level (blank), the top is the largest sum or ``full``."""
    if w <= 0 or len(values) < 2:
        return
    vals = list(values)[-w:]
    top = max(max(vals), full)
    levels = canvas.glyphs.spark
    x0 = x + w - len(vals)
    for i, v in enumerate(vals):
        if v > 0:
            canvas.text_ellipsis(x0 + i, y, levels[max(1, min(len(levels) - 1, int(v / top * (len(levels) - 1) + 0.5)))], 1, V_SPARK)


def _uptime(s: Any) -> str:
    if not isinstance(s, (int, float)):
        return "-"
    s = int(s)
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    return f"{d}d {h}h" if d else f"{h}h {rem // 60}m"


class StationWidget:
    """Battery, signal strength, sensor status, uptime, firmware, last packet."""

    size_hints = SizeHints((34, 6), (46, 8), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("station") and not f.get("hub"):
            notice(canvas, view, "waiting for packets")
            return
        bat = f.get("battery")
        low = any(i.key == "battery" for i in view.items)
        sensors = f.get("sensors", "ok")
        age = f.get("last_packet")
        rows = [
            [("station ", C_DIM, False), (str(f.get("station") or "-"), C_WHITE, False), ("  hub ", C_DIM, False), (str(f.get("hub") or "-"), C_WHITE, False)],
            [("battery ", C_DIM, False), (_n(bat, 2, " V"), C_RED if low else C_GREEN, False)],
            [("signal ", C_DIM, False), (_n(f.get("rssi"), 0, " dBm"), C_WHITE, False), ("  hub ", C_DIM, False), (_n(f.get("hub_rssi"), 0, " dBm"), C_WHITE, False)],
            [("sensors ", C_DIM, False), (str(sensors), C_GREEN if sensors == "ok" else C_YELLOW, sensors != "ok")]
            + ([(" " + ", ".join(x for x in (f.get("sensor_notes"), f.get("sensor_raw") and "raw " + f["sensor_raw"]) if x), C_DIM, False)]
               if f.get("sensor_notes") or f.get("sensor_raw") else []),
            [("uptime ", C_DIM, False), (_uptime(f.get("uptime")), C_WHITE, False), ("  hub ", C_DIM, False), (_uptime(f.get("hub_uptime")), C_WHITE, False)],
            [("firmware ", C_DIM, False), (str(f.get("firmware") or "-"), C_WHITE, False), ("  hub ", C_DIM, False), (str(f.get("hub_firmware") or "-"), C_WHITE, False)],
            [("last packet ", C_DIM, False), (fmt_age(view.now - age) if isinstance(age, (int, float)) else "-", C_WHITE, False),
             (f"  {f.get('packets', 0)} packets", C_DIM, False)],
        ]
        if f.get("online") is False:
            rows.append([("station offline", C_RED, True)])
        for y, parts in enumerate(rows):
            _put(canvas, 0, y, parts)


WeatherFlowPlugin.widgets = {"now": NowWidget, "wind": WindWidget, "history": HistoryWidget, "station": StationWidget,
                             **wpro.PRO_WIDGETS}
