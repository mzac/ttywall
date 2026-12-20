"""weatherflow plugin: a WeatherFlow Tempest (or AIR/SKY) station from the UDP broadcasts of its hub (docs/plugins/weatherflow.md).

Read-only in the strictest way: it listens on a UDP port and never sends a packet. Only the latest values and short
histories are kept in memory (plus the day's rain total in the runtime state, so a restart keeps it). A station that
sends nothing for ``stale_minutes`` becomes a problem and the source goes stale; with no packet ever received the
message says the UDP broadcast probably does not reach the container (host networking).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, tzinfo
from typing import Any, Callable, Mapping, Sequence

from ttywall.plugin_api import Canvas, Context, Item, Plugin, Severity, Snapshot, SizeHints, SourceView, TermProfile
import ttywall.plugins._tempest as tp
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, V_SPARK, draw_big, fmt_age,
                                     notice, spark, zone)

log = logging.getLogger(__name__)

SEVERITY_DEFAULTS = {"offline": "warn", "sensor": "warn", "battery": "warn", "lightning": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
WIND_UNITS = {"ms": ("m/s", 1.0), "kmh": ("km/h", 3.6), "mph": ("mph", 2.2369363), "kn": ("kn", 1.9438445)}
DEFAULT_WIND = {"metric": "kmh", "imperial": "mph"}
PRECIP = {0: "none", 1: "rain", 2: "hail", 3: "rain+hail"}
HOURS_KEPT = 24
TREND_SPAN = 3 * 3600.0         # the pressure trend is the change over 3 hours
TREND_MIN_SPAN = 5400.0         # needs at least 90 minutes of history, scaled to 3 hours
STEADY_HPA = 1.0                # less than this over 3 hours is "steady"
RAIN_NOW_S = 15 * 60            # a rain-start event keeps the "raining" item this long
WIND_WINDOW = 600.0             # seconds of rapid wind kept for the compass and the gust sparkline
WIND_BUCKET = 30.0
MAX_OTHER = 64                  # other stations' serial numbers remembered (only counted)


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


class WeatherFlowPlugin(Plugin):
    api = 1
    name = "weatherflow"
    title = "WeatherFlow Tempest"
    category = "home"
    summary = "A Tempest weather station from its hub's local UDP broadcasts."
    keywords = ("weather", "tempest", "weatherflow", "wind", "rain", "lightning", "udp")
    default_interval = 30.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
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
                         "description": "Where the day's rain total restarts at midnight. Empty: the server's zone",
                         "x-ttywall": {"order": 8}},
            "stale_minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "default": 5, "title": "Offline after",
                              "description": "Minutes without a packet before the station is offline and the data stale",
                              "x-ttywall": {"order": 9, "unit": "min"}},
            "history_hours": {"type": "integer", "minimum": 1, "maximum": HOURS_KEPT, "default": 6,
                              "title": "History shown", "description": "Hours the history widget shows (kept in memory)",
                              "x-ttywall": {"order": 10, "unit": "h"}},
            "lightning_km": {"type": "number", "minimum": 1, "maximum": 100, "default": 10, "title": "Lightning distance",
                             "description": "A strike closer than this is a problem (km)",
                             "x-ttywall": {"order": 11, "unit": "km"}},
            "lightning_minutes": {"type": "integer", "minimum": 1, "maximum": 720, "default": 30,
                                  "title": "Lightning stays", "description": "Minutes a close strike stays a problem",
                                  "x-ttywall": {"order": 12, "unit": "min"}},
            "low_battery_v": {"type": "number", "minimum": 0, "maximum": 10, "default": 2.4, "title": "Low battery",
                              "description": "Battery voltage below this is a problem (Tempest: 2.4 V)",
                              "x-ttywall": {"order": 13, "unit": "V", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 14, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self.now = now
        self.min_gap = 1.0       # seconds between publishes (rapid wind comes every 3 s)
        self._reset()

    def _reset(self) -> None:
        self.units, self.wind_key, self.elevation, self.tzname = "metric", "kmh", None, ""
        self.wind_unit, self.wind_k, self.stale_s, self.hours, self.name_ = "km/h", 3.6, 300.0, 6, ""
        self.sev = dict(SEVERITY_DEFAULTS)
        self.port, self.low_v, self.light_km, self.light_min = 50222, 2.4, 10.0, 30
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
        self.precip_event = 0.0
        self.strike_events: deque[float] = deque(maxlen=2000)
        self.strike_obs: deque[tuple[float, float]] = deque(maxlen=300)
        self.last_strike: tuple[float, float | None, float | None] | None = None
        self.rapid: deque[tuple[float, float, float | None]] = deque(maxlen=int(WIND_WINDOW / 2) + 20)
        self.device: dict[str, Any] = {}
        self.hubinfo: dict[str, Any] = {}
        self.dirty = False
        self.wake: asyncio.Event | None = None

    # ---- time zone and the day's rain ------------------------------------------------------------------------

    def _day(self, ts: float) -> str:
        tz: tzinfo | None = zone(self.tzname) if self.tzname else None
        return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")

    def _roll_rain(self, now: float) -> bool:
        day = self._day(now)
        if self.rain["day"] != day:
            self.rain = {"day": day, "mm": 0.0, "ts": self.rain.get("ts", 0.0)}
            return True
        return False

    def _save_rain(self, ctx: Context) -> None:
        if self.rain != self.rain_saved:
            self.rain_saved = dict(self.rain)
            ctx.save_state({"rain": dict(self.rain)})

    # ---- packets ---------------------------------------------------------------------------------------------

    def accepts(self, pkt: Mapping[str, Any]) -> bool:
        serial, hub = pkt["serial"], pkt.get("hub")
        if self.accept_serials:
            return serial in self.accept_serials or (hub is not None and hub in self.accept_serials)
        if self.hub is None:
            self.hub = hub or serial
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
            if self.last_strike is None or pkt["ts"] >= self.last_strike[0]:
                self.last_strike = (pkt["ts"], pkt["distance"], pkt["energy"])
        elif kind == "evt_precip":
            self.precip_event = max(self.precip_event, pkt["ts"])
        elif kind == "device_status":
            self.device = {k: pkt.get(k) for k in ("rssi", "hub_rssi", "uptime", "voltage", "sensor_status", "firmware")} | {"serial": pkt["serial"]}
        elif kind == "hub_status":
            self.hubinfo = {k: pkt.get(k) for k in ("rssi", "uptime", "firmware")} | {"serial": pkt["serial"]}
        self.dirty = True
        if self.wake is not None:
            self.wake.set()

    def _obs(self, pkt: Mapping[str, Any], now: float) -> None:
        ts = pkt["ts"]
        self.last_obs = {**(self.last_obs or {}), **pkt}   # AIR + SKY alternate: keep each one's keys, else flags flap
        keys = [k for k in pkt if k not in ("type", "serial", "hub", "ts", "rain", "strike_count", "strike_dist")]
        for k in keys:
            self.latest[k] = pkt[k]
        if pkt.get("strike_count"):
            self.latest["strike_dist"] = pkt.get("strike_dist")
        self.latest["serial_obs"] = pkt["serial"]
        newer = ts > self.obs_t
        if newer:
            self.obs_t, self.obs_ts = ts, now
            if pkt.get("rain") is not None:
                self.latest["rain"] = pkt["rain"]
        if pkt.get("rain") is not None and ts > self.rain["ts"]:
            self._roll_rain(now)
            if self._day(ts) == self.rain["day"]:     # an observation from yesterday does not count for today
                self.rain["mm"] = round(self.rain["mm"] + pkt["rain"], 3)
            self.rain["ts"] = ts
        if pkt.get("strike_count"):
            self.strike_obs.append((ts, pkt["strike_count"]))
        if newer:
            slp = tp.sea_level(self.latest.get("pressure"), self.latest.get("temp"), self.elevation)
            self.series.append((ts, self.latest.get("temp"), slp, self.latest.get("wind_avg"), pkt.get("rain")))

    # ---- facts and items -------------------------------------------------------------------------------------

    def _setup(self, ctx: Context) -> None:
        cfg = ctx.config
        self.units = cfg.get("units", "metric")
        self.wind_key = cfg.get("wind_unit") or DEFAULT_WIND[self.units]
        self.wind_unit, self.wind_k = WIND_UNITS[self.wind_key]
        self.elevation = cfg.get("elevation")
        self.tzname = cfg.get("timezone") or ""
        self.stale_s = float(cfg.get("stale_minutes", 5)) * 60
        self.hours = int(cfg.get("history_hours", 6))
        self.name_ = str(cfg.get("name") or "")
        self.sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        self.accept_serials = tuple(str(s).strip() for s in cfg.get("serials") or [] if str(s).strip())
        self.port = int(cfg.get("port", 50222))
        self.low_v = float(cfg.get("low_battery_v", 2.4))
        self.light_km = float(cfg.get("lightning_km", 10))
        self.light_min = int(cfg.get("lightning_minutes", 30))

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

    def lightning_hour(self, now: float) -> int:
        lo = now - 3600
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
        f.update(place=self.name_ or (L.get("serial_obs") or self.hub or "Tempest"), station=L.get("serial_obs") or self.hub or "",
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
        f["rain_history"] = [_r(self._rain(v), 2) for v in bucketise([(p[0], p[4]) for p in pts if p[4] is not None], t0, t1, n, "sum")]
        f["history_hours"] = self.hours
        f["strip"] = " ".join(x for x in (f"{f['temperature']:g}{tu}" if f["temperature"] is not None else "",
                                          f"{f['humidity']:g}%" if f["humidity"] is not None else "",
                                          f"{f['wind']:g} {self.wind_unit}" if f["wind"] is not None else "") if x)
        return {k: v for k, v in f.items() if v is not None}

    def items(self, now: float, facts: Mapping[str, Any]) -> list[Item]:
        sev = {k: Severity.parse(v) for k, v in self.sev.items()}
        name = str(facts["place"])
        out: list[Item] = []
        if self.offline(now):
            if self.packets == 0:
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
        if facts.get("raining"):
            out.append(Item("rain", f"{name} rain", Severity.INFO, "raining", labels={"kind": "rain"}))
        return out

    def snapshot(self, now: float) -> Snapshot:
        facts = self.facts(now)
        return Snapshot(items=self.items(now, facts), facts=facts)

    # ---- run -------------------------------------------------------------------------------------------------

    async def run(self, ctx: Context) -> None:
        self._reset()
        self._setup(ctx)
        cfg = ctx.config
        now = self.now()
        self.started = now
        saved = ctx.load_state()
        r = saved.get("rain") if isinstance(saved, dict) else None
        if isinstance(r, dict) and r.get("day") == self._day(now) and isinstance(r.get("mm"), (int, float)):
            self.rain = {"day": r["day"], "mm": float(r["mm"]), "ts": float(r.get("ts") or 0.0)}
        else:
            self._roll_rain(now)
        self.rain_saved = dict(self.rain)
        self.wake = asyncio.Event()
        listener = await tp.listen(str(cfg.get("bind", "0.0.0.0")), self.port, self.on_datagram)
        try:
            ctx.publish(self.snapshot(now))
            last_pub = last_alive = now
            was_offline = False
            while True:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                self.wake.clear()
                now = self.now()
                if self._roll_rain(now):
                    self.dirty = True
                off = self.offline(now)
                if off:
                    msg = (f"no packets for {int((now - (self.last_packet or self.started)) // 60)} min"
                           if self.packets else f"no packets received on UDP {self.port} (does the broadcast reach this host?)")
                    ctx.set_status("stale", msg)
                if (self.dirty and now - last_pub >= self.min_gap) or off != was_offline:
                    self.dirty = False
                    last_pub = now
                    was_offline = off
                    self._save_rain(ctx)
                    ctx.publish(self.snapshot(now))
                if not off and now - last_alive >= ctx.interval / 2:
                    last_alive = now
                    ctx.set_status("fresh")
        finally:
            listener.close()

    async def test(self, ctx: Context) -> str:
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
        return f"receiving Tempest packets on UDP {port}"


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
        feels = [("feels ", C_DIM, False), (_n(f.get("apparent"), 1, tu), C_WHITE, False)]
        big = None
        left = 0
        if canvas.w >= 56 and canvas.h >= 7 and "temperature" in f:
            big = draw_big(canvas, 0, 1, _n(f["temperature"], 0), C_WHITE, canvas.w // 2 - 2, canvas.h - 1)
        if big:
            left = big[0] + 2
            lines.append(feels)
        else:
            lines.append([(_n(f.get("temperature"), 1, tu), C_WHITE, True), ("  feels ", C_DIM, False), (_n(f.get("apparent"), 1, tu), C_WHITE, False)])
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
        rain = [("rain today ", C_DIM, False), (_n(f.get("rain_today"), 1, " " + f.get("rain_unit", "")), C_WHITE, False)]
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
            val = _n(now_v, 2 if unit == "inHg" else d, unit if unit in ("C", "F", "%") else "")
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


WeatherFlowPlugin.widgets = {"now": NowWidget, "wind": WindWidget, "history": HistoryWidget, "station": StationWidget}
