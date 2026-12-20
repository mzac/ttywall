"""rtl433 plugin: 433/868/915 MHz sensors decoded by rtl_433 (docs/plugins/rtl433.md).

ttywall does not drive the radio. rtl_433 runs where the dongle is and publishes decoded JSON; this source only
listens, over MQTT (subscribe only: ``_mqtt.Subscriber`` cannot publish) or over rtl_433's HTTP stream (GET).

Privacy first: a radio hears the neighbours. Nothing is shown unless a device is approved in ``devices``; an event of
an unapproved device is dropped on arrival (never stored, logged or published). With ``discover`` on, only the
model, id and channel of recent unapproved devices are kept in memory so they can be approved.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets as _secrets
import shlex
import ssl
import time
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
import ttywall.plugins._weather_pro as wpro
from ttywall.plugins._common import C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, draw_table, fmt_age, notice
from ttywall.plugins._mqtt import MqttAuthError, MqttError, Subscriber, topic_matches, valid_filter

log = logging.getLogger(__name__)

DEFAULT_TOPIC = "rtl_433/+/events"
MAX_DEVICES = 50
MAX_SEEN = 100
MAX_FIELDS = 32
MAX_PAYLOAD = 16384
PUBLISH_EVERY = 1.0
DEFAULT_STALE = 1800.0
DEFAULT_DROP = ["TPMS"]
# top-level keys that are radio or identity metadata, never values
META = frozenset({"time", "id", "channel", "model", "type", "subtype", "mic", "protocol", "freq", "freq1", "freq2", "rssi",
                  "snr", "noise", "mod", "raw_msg", "codes", "count", "num_rows", "rows", "row_len", "len", "lat", "lon"})
LIMIT_RE = re.compile(r"^([A-Za-z0-9_]{1,40})(>=|<=|>|<)(-?\d+(?:\.\d+)?)$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
TRUE_WORDS = frozenset({"1", "true", "yes", "on", "open", "opened", "wet", "alarm", "detected", "triggered", "low"})
LEAK_KEYS = ("leak", "water", "water_leak", "wet", "flood", "detect_wet")
BATTERY_LOW_WORDS = frozenset({"0", "low", "false", "no", "bad"})
OPEN_KEYS = ("contact_open", "open", "opened", "door_open", "window_open")
ALARM_KEYS = ("alarm", "tamper", "triggered")
# main values shown in the list, in order: (field, label suffix, decimals)
MAIN = (("temperature_C", " C", 1), ("temperature_F", " F", 1), ("humidity", "%", 0), ("wind_avg_km_h", " km/h", 0),
        ("wind_avg_m_s", " m/s", 1), ("wind_avg_mi_h", " mph", 0), ("rain_mm", " mm", 1), ("rain_in", " in", 2),
        ("power_W", " W", 0), ("pressure_hPa", " hPa", 0), ("moisture", "%", 0), ("battery_V", " V", 2))
SEV_WORD = {"ok": ("OK", C_GREEN), "info": ("INFO", 6), "warn": ("WARN", C_YELLOW), "crit": ("CRIT", C_RED),
            "unknown": ("UNKN", C_GREY)}
SEV_ORDER = {"crit": 0, "warn": 1, "unknown": 2, "info": 3, "ok": 4}


def fmt_num(v: float, nd: int = 1) -> str:
    return f"{v:.{nd}f}"


def clean(v: Any, n: int = 40) -> str:
    """Untrusted text from the radio: printable ASCII only, cut short."""
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in str(v))[:n]


# ---- device lines ----------------------------------------------------------------------------------------------


def parse_device(line: str, n: int = 0) -> dict[str, Any]:
    """``freezer model=Acme-Thermo id=1234 channel=1 weather stale=900 warn=temperature_C>-10 crit=temperature_C>-5``.

    The first word is the name. ``model`` is required; ``id`` and ``channel`` narrow the match (without ``id`` a new id
    after a battery change still matches). ``warn``/``crit`` may repeat. ``open_warn=300`` warns when a door sensor has
    been open that many seconds."""
    try:
        words = shlex.split(line)
    except ValueError as e:
        raise ValueError(f"device {n}: {e}") from None
    if not words:
        raise ValueError(f"device {n}: empty line")
    dev: dict[str, Any] = {"name": words[0], "weather": False, "limits": []}
    if "=" in words[0]:
        raise ValueError(f"device {n}: start with a name (a word), then model=...")
    if not NAME_RE.match(words[0]):
        raise ValueError(f"device {n}: the name may use letters, digits, _ . - (up to 40, it is part of item and fact keys)")
    for w in words[1:]:
        if w == "weather":
            dev["weather"] = True
            continue
        key, eq, val = w.partition("=")
        if not eq:
            raise ValueError(f"device {dev['name']!r}: {w!r} is not key=value")
        if key in ("model", "id", "channel"):
            dev[key] = val
        elif key in ("stale", "open_warn"):
            try:
                dev[key] = float(val)
            except ValueError:
                raise ValueError(f"device {dev['name']!r}: {key} needs seconds") from None
            if dev[key] <= 0:
                raise ValueError(f"device {dev['name']!r}: {key} must be above 0")
        elif key == "weather":
            dev["weather"] = val.lower() in TRUE_WORDS
        elif key in ("warn", "crit"):
            m = LIMIT_RE.match(val)
            if not m:
                raise ValueError(f"device {dev['name']!r}: {key} looks like temperature_C>-10 (also >=, <, <=)")
            dev["limits"].append((key, m.group(1), m.group(2), float(m.group(3))))
        else:
            raise ValueError(f"device {dev['name']!r}: unknown key {key!r}")
    if not dev.get("model"):
        raise ValueError(f"device {dev['name']!r}: model= is required")
    return dev


def parse_devices(lines: Any) -> list[dict[str, Any]]:
    out = [parse_device(str(x), i) for i, x in enumerate(lines or [], 1) if str(x).strip()]
    names = [d["name"] for d in out]
    if len(set(names)) != len(names):
        raise ValueError("device names must be unique")
    return out


def is_dropped(ev: Mapping[str, Any], drop: list[str]) -> bool:
    """A whole class of devices (TPMS tyre sensors by default): matches the event's ``type`` or part of its model."""
    typ, model = str(ev.get("type", "")).lower(), str(ev.get("model", "")).lower()
    return any(d.lower() == typ or d.lower() in model for d in drop if d)


def matches(dev: Mapping[str, Any], ev: Mapping[str, Any]) -> bool:
    if str(ev.get("model", "")).lower() != str(dev["model"]).lower():
        return False
    for k in ("id", "channel"):
        if k in dev and str(ev.get(k, "")) != str(dev[k]):
            return False
    return True


def numeric(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) == float("inf"):
        return None
    return float(v)


def truthy(v: Any) -> bool:
    return v is True or (isinstance(v, (int, float)) and not isinstance(v, bool) and v != 0) or \
        (isinstance(v, str) and v.strip().lower() in TRUE_WORDS)


def battery_low(f: Mapping[str, Any]) -> bool:
    """rtl_433's ``battery_ok`` is 1/0 (some devices a 0..1 level); a few report ``battery`` as OK/LOW."""
    for key in ("battery_ok", "battery"):
        v = f.get(key)
        if v is None or v == "":
            continue
        if isinstance(v, str):
            return v.strip().lower() in BATTERY_LOW_WORDS
        return numeric(v) == 0.0 or v is False
    return False


# ---- the devices ----------------------------------------------------------------------------------------------


class Devices:
    """Approved devices and what they last said, plus the seen list. Transport-free: ``feed`` takes decoded events."""

    def __init__(self, devs: list[dict[str, Any]], drop: list[str], clock: Callable[[], float], *, discover: bool = False,
                 stale: float = DEFAULT_STALE, seen_ttl: float = 3600.0, bases: Mapping[str, Any] | None = None) -> None:
        self.devs, self.drop, self.clock, self.discover = devs, drop, clock, discover
        self.stale, self.seen_ttl = stale, seen_ttl
        self.since = clock()
        self.cur: dict[str, dict[str, Any]] = {}
        self.seen: dict[tuple[str, str, str], list[float]] = {}
        self.bases: dict[str, list[Any]] = {k: list(v) for k, v in (bases or {}).items() if isinstance(v, (list, tuple)) and len(v) == 2}
        self.bases_dirty = False
        self.dropped = 0
        self.unmatched = 0

    def feed(self, ev: Any) -> bool:
        """One decoded event. Returns True when it changed what is shown."""
        if not isinstance(ev, dict) or not isinstance(ev.get("model"), str):
            return False
        if is_dropped(ev, self.drop):
            self.dropped += 1
            return False
        for dev in self.devs:
            if matches(dev, ev):
                self._store(dev, ev)
                return True
        self.unmatched += 1                   # counted only: nothing about the device is kept
        if self.discover:
            self._see(ev)
        return False

    def _see(self, ev: Mapping[str, Any]) -> None:
        key = (clean(ev["model"]), clean(ev.get("id", "")), clean(ev.get("channel", "")))
        now = self.clock()
        e = self.seen.get(key)
        if e is None:
            if len(self.seen) >= MAX_SEEN:
                self.seen.pop(min(self.seen, key=lambda k: self.seen[k][0]))
            e = self.seen[key] = [now, 0.0]
        e[0], e[1] = now, e[1] + 1

    def _store(self, dev: Mapping[str, Any], ev: Mapping[str, Any]) -> None:
        now = self.clock()
        fields: dict[str, Any] = {}
        for k, v in ev.items():
            if k in META or len(fields) >= MAX_FIELDS or not re.fullmatch(r"[A-Za-z0-9_]{1,40}", str(k)):
                continue
            if numeric(v) is not None:
                fields[k] = v
            elif isinstance(v, str) and v:
                fields[k] = clean(v, 24)
            elif isinstance(v, bool):
                fields[k] = v
        c = self.cur.get(dev["name"])
        prev = c["fields"] if c else {}
        merged = {**prev, **fields}           # a device that sends different packets keeps the older values
        opened = any(k in merged and truthy(merged[k]) for k in OPEN_KEYS) or str(merged.get("state", "")).lower() in ("open", "opened")
        self.cur[dev["name"]] = {"fields": merged, "ts": now, "open_since": (c or {}).get("open_since") or now if opened else None}
        self._rain_base(dev["name"], merged, now)

    def _rain_base(self, name: str, f: Mapping[str, Any], now: float) -> None:
        for key in ("rain_mm", "rain_in"):
            v = numeric(f.get(key))
            if v is None:
                continue
            day = time.strftime("%Y-%m-%d", time.localtime(now))
            b = self.bases.get(f"{name}/{key}")
            if b is None or b[0] != day or v < float(b[1]):
                self.bases[f"{name}/{key}"] = [day, v if (b is None or b[0] != day) else 0.0]
                self.bases_dirty = True

    def rain_today(self, name: str, fields: Mapping[str, Any]) -> tuple[float, str] | None:
        for key, unit in (("rain_mm", "mm"), ("rain_in", "in")):
            v = numeric(fields.get(key))
            b = self.bases.get(f"{name}/{key}")
            if v is not None and b is not None:
                return max(0.0, round(v - float(b[1]), 3)), unit
        return None

    # -- judging

    def judge(self, dev: Mapping[str, Any], c: Mapping[str, Any] | None) -> tuple[Severity, str]:
        now = self.clock()
        stale = float(dev.get("stale") or self.stale)
        if c is None:
            if stale and now - self.since > stale:
                return Severity.UNKNOWN, f"not heard since ttywall started ({fmt_age(now - self.since)})"
            return Severity.OK, "waiting for the first message"
        age = now - c["ts"]
        if stale and age > stale:
            return Severity.UNKNOWN, f"no message for {fmt_age(age)}"
        f = c["fields"]
        sev, why = Severity.OK, ""

        def raise_to(s: Severity, text: str) -> None:
            nonlocal sev, why
            if s > sev:
                sev, why = s, text

        for kind, field, op, limit in dev["limits"]:
            v = numeric(f.get(field))
            if v is None:
                continue
            hit = {">": v > limit, ">=": v >= limit, "<": v < limit, "<=": v <= limit}[op]
            if hit:
                raise_to(Severity.CRIT if kind == "crit" else Severity.WARN, f"{field} {fmt_num(v, 1)} ({op}{fmt_num(limit, 1)})")
        if battery_low(f):
            raise_to(Severity.WARN, "battery low")
        if any(k in f and truthy(f[k]) for k in LEAK_KEYS):
            raise_to(Severity.CRIT, "leak detected")
        if any(k in f and truthy(f[k]) for k in ALARM_KEYS):
            raise_to(Severity.WARN, "alarm")
        if c.get("open_since") is not None:
            open_for = now - c["open_since"]
            limit = dev.get("open_warn")
            raise_to(Severity.WARN if limit and open_for > limit else Severity.INFO, f"open for {fmt_age(open_for)}")
        return sev, why

    def main(self, fields: Mapping[str, Any]) -> str:
        parts = []
        for key, suffix, nd in MAIN:
            v = numeric(fields.get(key))
            if v is not None:
                parts.append(f"{fmt_num(v, nd)}{suffix}")
            if len(parts) >= 3:
                break
        return "  ".join(parts)

    # -- publishing

    def snapshot(self, source: str = "") -> Snapshot:
        now = self.clock()
        items, rows, facts = [], [], {}
        weather: dict[str, Any] = {}
        for dev in self.devs:
            c = self.cur.get(dev["name"])
            sev, why = self.judge(dev, c)
            f = c["fields"] if c else {}
            main = self.main(f)
            bat = ""
            if f.get("battery_ok") is not None or "battery" in f:
                bat = "low" if battery_low(f) else "ok"
            name = dev["name"]
            items.append(Item(f"device/{name}", name, sev, main + (f" ({why})" if why and main else why),
                              labels={"kind": "device", "model": clean(dev["model"])}))
            rows.append({"name": name, "state": sev.name.lower(), "why": why, "ts": c["ts"] if c else None, "battery": bat,
                         "main": main})
            for k, v in f.items():
                facts[f"device/{name}/{k}"] = v
            if c:
                facts[f"device/{name}/ts"] = c["ts"]
                if dev["weather"]:
                    for k, v in self._weather(dev, c).items():
                        weather.setdefault(k, v)
        facts.update(weather)
        rows.sort(key=lambda r: (SEV_ORDER.get(r["state"], 9), r["name"].lower()))
        bad = sum(1 for r in rows if r["state"] not in ("ok", "info"))
        facts.update({"devices": rows, "total": len(rows), "bad": bad, "dropped": self.dropped, "ignored": self.unmatched,
                      "summary": f"{len(rows)} device{'' if len(rows) == 1 else 's'}" + (f", {bad} not fine" if bad else "")})
        if self.discover:
            seen = []
            for (model, did, ch), (ts, n) in sorted(self.seen.items(), key=lambda kv: -kv[1][0]):
                if now - ts <= self.seen_ttl:
                    seen.append({"model": model, "id": did, "channel": ch, "last": ts, "count": int(n)})
            facts["seen"] = seen
        return Snapshot(items=tuple(items), facts=facts)

    def _weather(self, dev: Mapping[str, Any], c: Mapping[str, Any]) -> dict[str, Any]:
        """The weather data contract (docs/weather-contract.md) from one station's fields, in the units it reports."""
        f, out = c["fields"], {}

        def pick(options: tuple[tuple[str, str, float], ...], name: str, unit_name: str) -> str | None:
            for key, unit, mult in options:
                v = numeric(f.get(key))
                if v is not None:
                    out[name] = round(v * mult, 3)
                    out[unit_name] = unit
                    return key
            return None

        pick((("temperature_C", "C", 1.0), ("temperature_F", "F", 1.0)), "temperature", "temp_unit")
        if numeric(f.get("humidity")) is not None:
            out["humidity"] = f["humidity"]
        wind_unit = next(((u, k) for k, u in (("km_h", "km/h"), ("m_s", "m/s"), ("mi_h", "mph"))
                          if numeric(f.get(f"wind_avg_{k}")) is not None or numeric(f.get(f"wind_max_{k}")) is not None), None)
        if wind_unit:
            u, k = wind_unit
            for name, key in (("wind", f"wind_avg_{k}"), ("wind_gust", f"wind_max_{k}")):
                if numeric(f.get(key)) is not None:
                    out[name] = f[key]
            out["wind_unit"] = u
        if numeric(f.get("wind_dir_deg")) is not None:
            out["wind_dir"] = f["wind_dir_deg"]
        pick((("pressure_hPa", "hPa", 1.0), ("pressure_kPa", "hPa", 10.0)), "pressure_station", "pressure_unit")
        pick((("rain_rate_mm_h", "mm", 1.0), ("rain_rate_in_h", "in", 1.0)), "rain_rate", "rain_unit")
        rt = self.rain_today(dev["name"], f)
        if rt is not None:
            out["rain_today"], out["rain_unit"] = rt
        for key in ("uvi", "uv"):
            if numeric(f.get(key)) is not None:
                out["uv"] = f[key]
                break
        if numeric(f.get("light_lux")) is not None:
            out["illuminance"] = f["light_lux"]
        if numeric(f.get("storm_dist_km")) is not None:
            out["lightning_dist"], out["dist_unit"] = f["storm_dist_km"], "km"
        out["observed_ts"] = c["ts"]
        return out


# ---- the plugin -------------------------------------------------------------------------------------------------


class Rtl433Plugin(Plugin):
    api = 1
    name = "rtl433"
    title = "rtl_433 sensors"
    category = "home"
    summary = "433/868/915 MHz sensors (weather stations, thermometers, leak and door sensors) decoded by rtl_433."
    keywords = ("rtl_433", "rtl-sdr", "433", "868", "915", "sensor", "weather station", "thermometer", "leak", "door", "mqtt")
    provides = ("weather",)   # a device marked ``weather`` fills the weather data contract (docs/weather-contract.md)
    weather_fields = frozenset({
        "temperature", "humidity", "wind", "wind_gust", "wind_dir", "pressure_station", "rain_rate", "rain_today", "uv",
        "illuminance", "lightning_dist", "observed_ts"})
    default_interval = 30.0
    inherits_server_mqtt = True      # input mqtt without a host: the broker ttywall itself uses

    @staticmethod
    def inherits_server_mqtt_when(raw: Mapping[str, Any]) -> bool:
        return str(raw.get("input") or "mqtt") == "mqtt"

    secrets = {"password": "Password of the MQTT user (optional; leave empty to use the server's own MQTT password when no broker is named)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["devices"],
        "properties": {
            "devices": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_DEVICES,
                        "title": "Approved devices",
                        "description": "One per line: a name, then model=... (required), id=..., channel=..., weather (this "
                                       "station fills the weather pages), stale=seconds, open_warn=seconds, and warn=/crit= "
                                       "limits such as warn=temperature_C>-10. Only these devices are shown; everything "
                                       "else rtl_433 hears is dropped. Example: freezer model=Acme-Thermo id=1234 "
                                       "channel=1 warn=temperature_C>-10",
                        "x-ttywall": {"order": 1}},
            "input": {"enum": ["mqtt", "http"], "default": "mqtt", "title": "Input",
                      "description": "mqtt: rtl_433 -F mqtt://broker (the broker ttywall uses when no host is named). "
                                     "http: rtl_433's own HTTP server (-F http), read from /stream",
                      "x-ttywall": {"order": 2}},
            "topic": {"type": "string", "maxLength": 200, "default": DEFAULT_TOPIC, "title": "Events topic",
                      "description": "Input mqtt: the topic rtl_433 publishes events to (+ and # work)",
                      "x-ttywall": {"order": 3}},
            "host": {"type": "string", "maxLength": 253, "title": "Broker or rtl_433 host",
                     "description": "Input mqtt: another broker (empty: the broker ttywall uses, Settings > MQTT). "
                                    "Input http: the host of the rtl_433 HTTP server, e.g. rtl433.example.net",
                     "x-ttywall": {"order": 4}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "title": "Port",
                     "description": "Broker: 1883, or 8883 with TLS. rtl_433 HTTP server: 8433", "x-ttywall": {"order": 5}},
            "tls": {"type": "boolean", "title": "TLS", "description": "Connect with TLS (the common options ca_file and "
                    "verify apply)", "x-ttywall": {"order": 6}},
            "username": {"type": "string", "maxLength": 128, "title": "User name",
                         "description": "Only when the broker needs a login to read", "x-ttywall": {"order": 7}},
            "drop": {"type": "array", "items": {"type": "string"}, "maxItems": 20, "default": DEFAULT_DROP,
                     "title": "Drop classes",
                     "description": "Events whose type equals, or model contains, one of these words are dropped before "
                                    "anything else (default TPMS: passing cars' tyre sensors)",
                     "x-ttywall": {"order": 8}},
            "stale_after": {"type": "number", "minimum": 0, "default": DEFAULT_STALE, "title": "Stale after",
                            "description": "A device with no message for this long becomes unknown (a per-device stale= wins). "
                                           "0: never", "x-ttywall": {"order": 9, "unit": "s"}},
            "discover": {"type": "boolean", "default": False, "title": "List devices seen",
                         "description": "Keep the model, id and channel of unapproved devices heard in the last hour in "
                                        "memory (fact seen) so they can be approved. Off: they are only counted",
                         "x-ttywall": {"order": 10}},
        },
    }

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock

    # -- configuration

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        try:
            parse_devices(options.get("devices"))
        except ValueError as e:
            return ["devices"], str(e)
        if str(options.get("input") or "mqtt") == "http":
            if not str(options.get("host") or "").strip():
                return ["host"], "input http needs the host of rtl_433's HTTP server"
        elif not valid_filter(str(options.get("topic") or DEFAULT_TOPIC)):
            return ["topic"], "not a valid MQTT topic filter"
        return None

    def _model(self, ctx: Context) -> Devices:
        devs = parse_devices(ctx.config.get("devices"))
        if not devs:
            raise ValueError("option devices needs at least one entry")
        drop = [str(x) for x in (ctx.config.get("drop") if ctx.config.get("drop") is not None else DEFAULT_DROP)]
        saved = ctx.load_state()
        bases = saved.get("rain") if isinstance(saved, dict) else None
        return Devices(devs, drop, self._clock, discover=bool(ctx.config.get("discover")),
                       stale=float(ctx.config.get("stale_after") if ctx.config.get("stale_after") is not None else DEFAULT_STALE),
                       bases=bases if isinstance(bases, dict) else None)

    def _sub(self, ctx: Context) -> Subscriber:
        host = str(ctx.config.get("host") or "")
        if not host:
            raise ValueError("no broker: set a host here or configure MQTT in the settings")
        tls = bool(ctx.config.get("tls"))
        port = int(ctx.config.get("port") or (8883 if tls else 1883))
        sslctx = None
        if tls:
            sslctx = ssl.create_default_context(cafile=ctx.config.get("ca_file") or None)
            if ctx.config.get("verify") is False:
                sslctx.check_hostname = False
                sslctx.verify_mode = ssl.CERT_NONE
        user = ctx.value("username") or None
        pw = (ctx.secret("password") or None) if user else None
        return Subscriber(host, port, client_id=f"ttywall-src-{_secrets.token_hex(4)}", username=user, password=pw,
                          tls=sslctx, timeout=float(ctx.config.get("timeout") or 10))

    # -- the two inputs: both yield decoded events through ``events(wait)`` (None = nothing within ``wait``)

    async def _mqtt_events(self, ctx: Context):
        topic = str(ctx.config.get("topic") or DEFAULT_TOPIC)
        sub = self._sub(ctx)
        try:
            await sub.connect()
            if await sub.subscribe([topic]):
                raise MqttError("the broker refused the subscription (check its access rules)")
        except MqttAuthError as e:
            await sub.close()
            raise AuthError(str(e)) from None
        except BaseException:
            await sub.close()
            raise

        async def events(wait: float) -> Any:
            msg = await sub.next(wait)
            if msg is None or not topic_matches(topic, msg[0]) or not msg[1]:
                return None
            try:
                return json.loads(msg[1][:MAX_PAYLOAD].decode("utf-8", "replace"))
            except ValueError:
                return None

        return events, sub.close, f"{sub.host}:{sub.port}"

    async def _http_events(self, ctx: Context):
        tls = bool(ctx.config.get("tls"))
        host = str(ctx.config.get("host") or "")
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        url = f"{'https' if tls else 'http'}://{host}:{int(ctx.config.get('port') or 8433)}/stream"
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=float(ctx.config.get("timeout") or 10))
        resp = await ctx.http().get(url, timeout=timeout)
        if resp.status in (401, 403):
            resp.release()
            raise AuthError(f"the rtl_433 HTTP server answered {resp.status}")
        if resp.status != 200:
            resp.release()
            raise ConnectionError(f"the rtl_433 HTTP server answered {resp.status}")
        q: asyncio.Queue[Any] = asyncio.Queue(maxsize=1000)

        async def pump() -> None:
            try:
                while True:
                    line = await resp.content.readline()
                    if not line:
                        raise ConnectionError("the rtl_433 stream ended")
                    text = line.decode("utf-8", "replace").strip()
                    if text.startswith("data:"):
                        text = text[5:].strip()
                    if text.startswith("{") and len(text) <= MAX_PAYLOAD:
                        try:
                            ev = json.loads(text)
                        except ValueError:
                            continue
                        if not q.full():
                            q.put_nowait(ev)
            except BaseException as e:  # noqa: BLE001 handed to the consumer
                while q.full():          # the error must reach the consumer even when events filled the queue
                    q.get_nowait()
                q.put_nowait(e if isinstance(e, Exception) else ConnectionError("stopped"))

        task = asyncio.create_task(pump())

        async def events(wait: float) -> Any:
            try:
                item = await asyncio.wait_for(q.get(), max(0.0, wait))
            except asyncio.TimeoutError:
                return None
            if isinstance(item, Exception):
                raise item
            return item

        async def close() -> None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            resp.release()

        return events, close, host

    async def _open(self, ctx: Context):
        return await (self._http_events(ctx) if str(ctx.config.get("input") or "mqtt") == "http" else self._mqtt_events(ctx))

    # -- run

    async def run(self, ctx: Context) -> None:
        model = self._model(ctx)
        events, close, where = await self._open(ctx)
        tick = max(1.0, min(ctx.interval / 2, 15.0))
        try:
            last, dirty = 0.0, True
            while True:
                now = time.monotonic()
                wait = max(0.05, (PUBLISH_EVERY - (now - last)) if dirty else (tick - (now - last)))
                ev = await events(wait)
                if ev is not None and model.feed(ev):
                    dirty = True
                now = time.monotonic()
                if (dirty and now - last >= PUBLISH_EVERY) or now - last >= tick:
                    ctx.publish(model.snapshot())
                    last, dirty = now, False
                    if model.bases_dirty:
                        ctx.save_state({"rain": model.bases})
                        model.bases_dirty = False
        finally:
            await close()

    async def test(self, ctx: Context) -> str:
        model = self._model(ctx)
        model.discover = True
        events, close, where = await self._open(ctx)
        try:
            end = time.monotonic() + min(float(ctx.config.get("timeout") or 10), 5.0)
            n = 0
            while time.monotonic() < end:
                ev = await events(max(0.05, end - time.monotonic()))
                if ev is not None:
                    n += 1
                    model.feed(ev)
        finally:
            await close()
        mine = sum(1 for d in model.devs if d["name"] in model.cur)
        return (f"connected to {where}; {n} message{'' if n == 1 else 's'} in 5 s: {mine} of {len(model.devs)} approved "
                f"device{'' if len(model.devs) == 1 else 's'} heard, {len(model.seen)} other device(s) nearby "
                f"(set discover to list them), {model.dropped} dropped")


# ---- widget -----------------------------------------------------------------------------------------------------


class ListWidget:
    """One row per approved device: name, main values, battery, age; the worst first."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("devices")
        if not rows:
            notice(canvas, view, "no devices yet" if rows is not None else "no data")
            return
        stale = view.status.state.value != "fresh"
        cols = (Column("DEVICE", 8, 9, max_width=28), Column("VALUES", 6, 10, max_width=34), Column("BAT", 3, 4),
                Column("STATE", 4, 8), Column("AGE", 3, 4, "r"))
        cells = []
        for r in rows:
            word, fg = SEV_WORD.get(r["state"], ("?", C_GREY))
            fg = C_GREY if stale else fg
            bat = {"ok": ("ok", C_DIM), "low": ("LOW", C_YELLOW)}.get(r["battery"], ("-", C_DIM))
            cells.append((Cell(r["name"], C_GREY if stale else C_WHITE), Cell(r["main"] or r["why"] or "-", fg, True), Cell(*bat),
                          Cell("STALE" if stale else word, fg, True),
                          Cell(fmt_age(view.now - r["ts"]) if r["ts"] else "-", C_DIM)))
        draw_table(canvas, cols, cells, hide_empty=False)


Rtl433Plugin.widgets = {"list": ListWidget, **wpro.widgets_for(Rtl433Plugin.weather_fields)}   # #568 panels
ListWidget.size_hints = SizeHints((40, 3), (80, 8), None, "both")
