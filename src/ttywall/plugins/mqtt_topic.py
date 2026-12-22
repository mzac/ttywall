"""mqtt_topic plugin: values and states from any MQTT topic (docs/plugins/mqtt_topic.md).

Read-only: it connects, subscribes and listens. It never publishes (``_mqtt.Subscriber`` has no way to).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import secrets as _secrets
import shlex
import ssl
import time
from collections import deque
from typing import Any, Callable, Mapping

import ttywall.plugins._weather as wx
import ttywall.plugins._weather_pro as wpro
from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, Cell, KpiTile, draw_big,
                                     draw_table, draw_tile_grid, fmt_age, fmt_num, notice, parse_options,
                                     threshold_severity)
from ttywall.plugins._mqtt import MqttAuthError, MqttError, Subscriber, topic_matches, valid_filter

log = logging.getLogger(__name__)

MAX_RULES = 50
MAX_TOPICS = 200           # distinct topics kept (wildcards can match thousands); the rest is counted, not shown
MAX_TEXT = 4096            # characters of a payload that are looked at
HISTORY = 60
PUBLISH_EVERY = 1.0        # at most one snapshot per second when messages arrive
OPTIONS = {"title": str, "path": str, "regex": str, "unit": str, "warn": float, "crit": float,
           "dir": ("above", "below"), "map": list, "stale": float, "scale": float, "decimals": int}
SEVERITIES = ("ok", "info", "warn", "crit", "unknown")
STATE_WORD = {"ok": ("OK", C_GREEN), "info": ("INFO", 6), "warn": ("WARN", C_YELLOW), "crit": ("CRIT", C_RED),
              "unknown": ("UNKN", C_GREY), "stale": ("STALE", C_GREY)}
STATE_ORDER = {"crit": 0, "warn": 1, "unknown": 2, "stale": 2, "info": 3, "ok": 4}


# ---- options ---------------------------------------------------------------------------------------------------


def parse_rule(line: str, n: int) -> dict[str, Any]:
    """``topic/filter [title=...] [path=a.b[0]] [regex=...] [unit=...] [warn=N] [crit=N] [dir=above|below]
    [map=offline:crit,online:ok] [stale=SECONDS] [scale=N] [decimals=N]``"""
    where = f"option topics, line {n}"
    try:
        parts = shlex.split(line)
    except ValueError:
        raise ValueError(f"{where}: unbalanced quotes") from None
    if not parts:
        raise ValueError(f"{where}: empty")
    flt = parts[0]
    if not valid_filter(flt):
        raise ValueError(f"{where}: not a valid MQTT topic filter (# only last, + only as a whole level)")
    opts = parse_options(shlex.join(parts[1:]), OPTIONS, where)
    if "regex" in opts:
        if len(opts["regex"]) > 200:
            raise ValueError(f"{where}: regex is too long")
        try:
            re.compile(opts["regex"])
        except re.error:
            raise ValueError(f"{where}: regex does not compile") from None
    if "path" in opts and not _path(opts["path"]):
        raise ValueError(f"{where}: path is empty or malformed (use a.b[0].c)")
    table: dict[str, str] = {}
    for ent in opts.pop("map", []):
        key, sep, sev = ent.rpartition(":")
        if not sep or not key or sev.lower() not in SEVERITIES:
            raise ValueError(f"{where}: map entries look like value:severity (ok, info, warn, crit, unknown)")
        table[key.strip().lower()] = sev.lower()
    if table:
        opts["map"] = table
    for k in ("stale", "scale"):
        if k in opts and not opts[k] > 0:
            raise ValueError(f"{where}: {k} must be above 0")
    if "decimals" in opts and not 0 <= opts["decimals"] <= 6:
        raise ValueError(f"{where}: decimals must be 0-6")
    if "title" in opts:
        opts["title"] = _clean(opts["title"])[:60]
    if "unit" in opts:
        opts["unit"] = _clean(opts["unit"])[:12]
    return {"filter": flt, **opts}


def _path(text: str) -> list[str | int] | None:
    """``a.b[0].c`` -> ['a', 'b', 0, 'c']"""
    out: list[str | int] = []
    for m in re.finditer(r"([^.\[\]]+)|\[(\d+)\]", text):
        out.append(int(m.group(2)) if m.group(2) is not None else m.group(1))
    if not out or re.sub(r"([^.\[\]]+)|\[(\d+)\]|\.", "", text):
        return None
    return out


def _clean(s: str) -> str:
    return "".join(c if c.isprintable() else " " for c in str(s))


def _walk(doc: Any, path: list[str | int]) -> Any:
    for k in path:
        if isinstance(k, int) or (isinstance(doc, list) and k.isdigit()):
            if not isinstance(doc, list) or int(k) >= len(doc):
                raise KeyError(k)
            doc = doc[int(k)]
        else:
            if not isinstance(doc, dict) or k not in doc:
                raise KeyError(k)
            doc = doc[k]
    return doc


# ---- the weather data contract (option ``weather``) -----------------------------------------------------------

# lists, histories and HH:MM texts cannot come from one value on one topic
_NOT_MAPPABLE = {"wind_dir_hist", "wind_dir_hist16", "wind_dir_bands", "lightning_band_edges", "lightning_bands",
                 "strikes", "hourly", "daily", "temp_high_time", "temp_low_time", "history_long_hours"}
WEATHER_FIELDS = frozenset(n for n in wx.FIELDS if n not in _NOT_MAPPABLE and "_history" not in n)
_TIME_FIELDS = {"observed_ts", "lightning_time", "sunrise_ts", "sunset_ts"}
_MAX_EPOCH = 1e11    # seconds; above it a topic sends milliseconds (needs scale=0.001), which no clock can show
_WEATHER_OPTIONS = ("path", "regex", "unit", "scale", "decimals", "stale")
# unit fact -> accepted spelling (lower case, no degree sign) -> what the weather widgets read
_UNITS = {"temp_unit": {"c": "C", "f": "F"},
          "wind_unit": {"km/h": "km/h", "kmh": "km/h", "m/s": "m/s", "ms": "m/s", "mph": "mph", "kn": "kn", "kt": "kn"},
          "pressure_unit": {"hpa": "hPa", "mbar": "mbar", "inhg": "inHg"},
          "rain_unit": {"mm": "mm", "mm/h": "mm", "in": "in", "in/h": "in", "inch": "in"},
          "dist_unit": {"km": "km", "mi": "mi"}}


def parse_weather(lines: Any) -> list[dict[str, Any]]:
    """The ``weather`` option: ``FIELD topic [path=...] [regex=...] [unit=...] [scale=N] [decimals=N] [stale=N]``,
    one contract field per line (several lines may read the same JSON topic)."""
    out: list[dict[str, Any]] = []
    units: dict[str, str] = {}
    for n, line in enumerate((str(x) for x in (lines or []) if str(x).strip()), 1):
        where = f"option weather, line {n}"
        head, rest = (line.split(None, 1) + [""])[:2]
        if head not in WEATHER_FIELDS:
            raise ValueError(f"{where}: starts with a weather field name such as temperature, humidity or wind")
        if any(r["field"] == head for r in out):
            raise ValueError(f"{where}: {head} is mapped twice")
        try:
            rule = parse_rule(rest, n)
        except ValueError as e:
            raise ValueError(str(e).replace("option topics", "option weather")) from None
        if "+" in rule["filter"] or "#" in rule["filter"]:
            raise ValueError(f"{where}: name one topic (no + or #)")
        if set(rule) - {"filter", *_WEATHER_OPTIONS}:
            raise ValueError(f"{where}: only path, regex, unit, scale, decimals and stale apply here")
        fact = wx.FIELDS[head][0]
        if fact:
            unit = _UNITS[fact].get(rule.get("unit", "").replace("\u00b0", "").strip().lower())
            if unit is None:
                allowed = ", ".join(dict.fromkeys(_UNITS[fact].values()))
                raise ValueError(f"{where}: {head} needs unit= one of {allowed}")
            if units.setdefault(fact, unit) != unit:
                raise ValueError(f"{where}: another line gives this kind of value in {units[fact]} (nothing is converted)")
            rule["unit"] = unit
        out.append({**rule, "field": head})
    if len(out) > MAX_RULES:
        raise ValueError(f"option weather: at most {MAX_RULES} lines")
    return out


def _condition_code(text: str, num: float | None) -> str:
    """A contract code as it is, a WMO weather code, else a Home Assistant weather state."""
    if num is not None:
        return wx.condition_from_wmo(int(num)) if num == int(num) else "unknown"
    t = text.strip().lower()
    return t if t in wx.CONDITIONS else wx.condition_from_ha(t)


class WeatherValues:
    """The last payload of each mapped weather topic, turned into contract facts."""

    def __init__(self, rules: list[dict[str, Any]], clock: Callable[[], float]) -> None:
        self.rules, self.clock = rules, clock
        self.cur: dict[str, tuple[str, float, bool]] = {}   # topic -> payload, received, retained

    def message(self, topic: str, payload: bytes, retained: bool) -> None:
        if not any(r["filter"] == topic for r in self.rules):
            return
        if not payload:
            self.cur.pop(topic, None)
            return
        self.cur[topic] = (payload[:MAX_TEXT * 4].decode("utf-8", "replace")[:MAX_TEXT], self.clock(), retained)

    def facts(self, default_stale: float) -> dict[str, Any]:
        """Only what was received, fits its rule and is not older than its ``stale``; never a guess."""
        now = self.clock()
        out: dict[str, Any] = {}
        live: float | None = None          # newest value that was not a retained one (whose age is unknown)
        for r in self.rules:
            got = self.cur.get(r["filter"])
            if got is None:
                continue
            payload, ts, retained = got
            stale = float(r.get("stale", default_stale) or 0)
            text, num, err = read_payload(r, payload)
            if err or (stale and now - ts > stale) or text.strip().lower() in ("", "null", "unknown", "unavailable"):
                continue
            field = r["field"]
            value: Any
            if field == "condition_code":
                value = _condition_code(text, num)
            elif field == "condition":
                value = _clean(text)[:24]
            elif field == "aqi_scale":
                value = text.lower() if text.lower() in ("us", "eu") else None
            elif num is None:
                value = None
            else:
                value = num * r.get("scale", 1.0)
                if not math.isfinite(value) or (field in _TIME_FIELDS and not 0 < value < _MAX_EPOCH):
                    continue
                value = round(value, r["decimals"] if "decimals" in r else 4)
            if value is None:
                continue
            out[field] = value
            unit_fact = wx.FIELDS[field][0]
            if unit_fact:
                out[unit_fact] = r["unit"]
            if not retained:
                live = ts if live is None else max(live, ts)
        if out.get("condition_code") and not out.get("condition"):
            out["condition"] = wx.CONDITION_LABELS[out["condition_code"]]
        if out and live is not None:
            out.setdefault("observed_ts", int(live))
        return wx.alias(out)


# ---- reading a payload -----------------------------------------------------------------------------------------


def read_payload(rule: Mapping[str, Any], payload: str) -> tuple[str, float | None, str]:
    """``(value text, number or None, error)``: the payload after ``path`` and ``regex``. ``error`` is non-empty
    when the rule cannot be applied to this payload."""
    s = payload.strip()
    if rule.get("path"):
        try:
            doc = json.loads(s)
        except ValueError:
            return s[:60], None, "payload is not JSON"
        try:
            v = _walk(doc, _path(rule["path"]) or [])
        except KeyError:
            return "", None, "path not found in the payload"
        s = ("true" if v else "false") if isinstance(v, bool) else "null" if v is None else (
            json.dumps(v, separators=(",", ":")) if isinstance(v, (dict, list)) else str(v))
    if rule.get("regex"):
        m = re.search(rule["regex"], s)
        if not m:
            return s[:60], None, "regex did not match"
        s = (m.group(1) if m.re.groups else m.group(0)) or ""
        s = s.strip()
    num: float | None
    try:
        num = float(s)
        if not math.isfinite(num):
            num = None
    except ValueError:
        num = None
    return s, num, ""


def judge(rule: Mapping[str, Any], text: str, num: float | None) -> tuple[Severity, str]:
    """Severity of a reading and a short reason: the ``map`` table first, then ``warn``/``crit``."""
    table = rule.get("map") or {}
    hit = table.get(text.strip().lower(), table.get("*")) if table else None
    if hit is not None:
        sev = Severity.parse(hit)
        return sev, "" if sev is Severity.OK else f"is {_clean(text)[:40]}"
    if num is not None and ("warn" in rule or "crit" in rule):
        sev = threshold_severity(num, rule.get("warn"), rule.get("crit"), rule.get("dir", "above"))
        lim = rule.get("crit") if sev is Severity.CRIT else rule.get("warn")
        word = "below" if rule.get("dir") == "below" else "above"
        return sev, "" if sev is Severity.OK else f"{word} {lim:g}"
    return Severity.OK, ""


def shown_value(rule: Mapping[str, Any], text: str, num: float | None) -> tuple[str, str]:
    """``(text to show, unit)``: numbers scaled and rounded, everything else as it came (cleaned, cut)."""
    unit = rule.get("unit", "")
    if num is None:
        return _clean(text)[:60], unit
    num = num * rule.get("scale", 1.0)
    if "decimals" in rule:
        return f"{num:.{rule['decimals']}f}", unit
    return fmt_num(num), unit


# ---- state -----------------------------------------------------------------------------------------------------


class Topics:
    """What the subscription has delivered: last payload, time and history per topic."""

    def __init__(self, rules: list[dict[str, Any]], clock: Callable[[], float]) -> None:
        self.rules, self.clock = rules, clock
        self.cur: dict[str, dict[str, Any]] = {}
        self.hist: dict[str, deque[float]] = {}
        self.ignored = 0
        self.since = clock()

    def rule_of(self, topic: str) -> int | None:
        for i, r in enumerate(self.rules):
            if topic_matches(r["filter"], topic):
                return i
        return None

    def message(self, topic: str, payload: bytes, retained: bool) -> None:
        if not payload:                       # an empty (retained) message clears the topic
            self.cur.pop(topic, None)
            self.hist.pop(topic, None)
            return
        i = self.rule_of(topic)
        if i is None:
            return
        if topic not in self.cur and len(self.cur) >= MAX_TOPICS:
            self.ignored += 1
            return
        text = payload[:MAX_TEXT * 4].decode("utf-8", "replace")[:MAX_TEXT]
        self.cur[topic] = {"rule": i, "payload": text, "ts": self.clock(), "retained": retained}
        _v, num, err = read_payload(self.rules[i], text)
        if num is not None and not err:
            self.hist.setdefault(topic, deque(maxlen=HISTORY)).append(num * self.rules[i].get("scale", 1.0))

    def name_of(self, rule: Mapping[str, Any], topic: str) -> str:
        t = _clean(topic)
        title = rule.get("title")
        if not title:
            return t
        flt = rule["filter"]
        if "+" not in flt and "#" not in flt:
            return title
        lead = re.split(r"[+#]", flt, maxsplit=1)[0]
        return f"{title} {t[len(lead):] if t.startswith(lead) and len(t) > len(lead) else t}"

    def rows(self, default_stale: float) -> list[dict[str, Any]]:
        now = self.clock()
        rows: list[dict[str, Any]] = []
        for topic, c in self.cur.items():
            rule = self.rules[c["rule"]]
            text, num, err = read_payload(rule, c["payload"])
            shown, unit = shown_value(rule, text, num)
            stale = float(rule.get("stale", default_stale) or 0)
            age = now - c["ts"]
            if err:
                sev, state, why = Severity.UNKNOWN, "unknown", err
            elif stale and age > stale:
                sev, state, why = Severity.UNKNOWN, "stale", f"no message for {fmt_age(age)} (last value {shown}{(' ' + unit) if unit else ''})"
            else:
                sev, why = judge(rule, text, num)
                state = sev.label
            rows.append({"name": self.name_of(rule, topic), "topic": _clean(topic), "value": shown, "unit": unit,
                         "number": None if num is None else round(num * rule.get("scale", 1.0), 6), "state": state,
                         "severity": sev.name.lower(), "why": why, "ts": c["ts"], "retained": c["retained"],
                         "history": list(self.hist.get(topic, ()))})
        for r in self.rules:                  # a fixed topic that never said anything
            flt = r["filter"]
            if "+" in flt or "#" in flt or flt in self.cur:
                continue
            stale = float(r.get("stale", default_stale) or 0)
            waited = now - self.since
            if stale and waited > stale:
                rows.append({"name": r.get("title") or _clean(flt), "topic": _clean(flt), "value": "", "unit": "",
                             "number": None, "state": "stale", "severity": "unknown", "ts": None, "retained": False,
                             "why": f"no message since ttywall connected ({fmt_age(waited)})", "history": []})
        rows.sort(key=lambda r: (STATE_ORDER.get(r["state"], 9), r["name"].lower()))
        return rows


# ---- the plugin ------------------------------------------------------------------------------------------------


class MqttTopicPlugin(Plugin):
    api = 1
    name = "mqtt_topic"
    title = "MQTT topics"
    category = "generic"
    summary = "Values and states from any MQTT topic, read from your broker."
    keywords = ("mqtt", "broker", "topic", "zigbee2mqtt", "tasmota", "sensor", "weather")
    provides = ("weather",)          # from the option ``weather``, see docs/weather-contract.md
    weather_fields = WEATHER_FIELDS
    default_interval = 30.0
    inherits_server_mqtt = True      # no host: the broker ttywall itself uses (scheduler, docs/plugins/mqtt_topic.md)
    secrets = {"password": "Password of the MQTT user (optional; leave empty to use the server's own MQTT password when no broker is named)"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "topics": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_RULES,
                       "title": "Topics",
                       "description": "One per line: a topic or filter (+ and # work), then optional key=value pairs: "
                                      "title, path (JSON, a.b[0]), regex, unit, warn, crit, dir=above|below, "
                                      "map=offline:crit,online:ok, stale (seconds), scale, decimals. "
                                      "Example: home/+/temperature path=value unit=C warn=26 crit=30",
                       "x-ttywall": {"order": 1}},
            "weather": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_RULES, "title": "Weather values",
                        "description": "Fills the weather pages. One per line: a weather field (temperature, humidity, "
                                       "pressure, wind, wind_dir, rain_today ...), one topic, then path, regex, unit, "
                                       "scale, decimals, stale. Values with a unit need unit=. "
                                       "Example: temperature station/outdoor path=temp unit=C",
                        "x-ttywall": {"order": 1.5}},
            "host": {"type": "string", "maxLength": 253, "title": "Broker",
                     "description": "Host name of another MQTT broker, e.g. mqtt.example.net. Empty: the broker ttywall uses "
                                    "(Settings > MQTT), with its port, TLS and login",
                     "x-ttywall": {"order": 2}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "title": "Port",
                     "description": "Default 1883, or 8883 with TLS", "x-ttywall": {"order": 3}},
            "tls": {"type": "boolean", "title": "TLS", "description": "Connect with TLS (verified like every source: "
                    "the common options ca_file and verify apply)", "x-ttywall": {"order": 4}},
            "username": {"type": "string", "maxLength": 128, "title": "User name",
                         "description": "Only when the broker needs a login to read", "x-ttywall": {"order": 5}},
            "stale_after": {"type": "number", "minimum": 0, "default": 0, "title": "Stale after",
                            "description": "A topic with no message for this long becomes unknown. 0: never (a per-topic stale= wins)",
                            "x-ttywall": {"order": 6, "unit": "s"}},
            "qos": {"type": "integer", "enum": [0, 1], "default": 0, "title": "QoS",
                    "description": "Subscription quality of service: 0 (at most once) or 1 (each message is acknowledged; "
                                   "the session is clean, so nothing is kept for ttywall while it is disconnected)",
                    "x-ttywall": {"order": 7}},
        },
    }

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock

    # -- configuration

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        try:
            weather = parse_weather(options.get("weather"))
        except ValueError as e:
            return ["weather"], str(e)
        if not weather and not any(str(x).strip() for x in options.get("topics") or []):
            return ["topics"], "give at least one entry in topics or weather"
        return None

    @staticmethod
    def _rules(ctx: Context) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        lines = [str(x) for x in (ctx.config.get("topics") or []) if str(x).strip()]
        weather = parse_weather(ctx.config.get("weather"))
        if not lines and not weather:
            raise ValueError("options topics and weather are empty")
        return [parse_rule(line, n) for n, line in enumerate(lines, 1)], weather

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
                          tls=sslctx, timeout=float(ctx.config.get("timeout") or 10),
                          qos=1 if int(ctx.config.get("qos") or 0) == 1 else 0)

    async def _open(self, ctx: Context, rules: list[dict[str, Any]]) -> Subscriber:
        sub = self._sub(ctx)
        try:
            await sub.connect()
            refused = await sub.subscribe(sorted({r["filter"] for r in rules}))
        except MqttAuthError as e:
            await sub.close()
            raise AuthError(str(e)) from None
        except BaseException:
            await sub.close()
            raise
        if refused:
            log.warning("mqtt_topic %s: the broker refused %d subscription(s)", ctx.id, len(refused))
            if len(refused) == len({r["filter"] for r in rules}):
                await sub.close()
                raise MqttError("the broker refused every subscription (check its access rules)")
        sub.refused = refused  # type: ignore[attr-defined]
        return sub

    # -- run

    async def run(self, ctx: Context) -> None:
        rules, mapped = self._rules(ctx)
        default_stale = float(ctx.config.get("stale_after") or 0)
        sub = await self._open(ctx, rules + mapped)
        tick = max(1.0, min(ctx.interval / 2, 15.0))
        try:
            topics = Topics(rules, self._clock)
            weather = WeatherValues(mapped, self._clock)
            last, dirty = 0.0, True
            broker = f"{sub.host}:{sub.port}"
            while True:
                now = time.monotonic()
                due = now - last
                wait = max(0.05, (PUBLISH_EVERY - due) if dirty else (tick - due))
                msg = await sub.next(wait)
                if msg is not None:
                    topics.message(*msg)
                    weather.message(*msg)
                    dirty = True
                now = time.monotonic()
                if (dirty and now - last >= PUBLISH_EVERY) or now - last >= tick:
                    ctx.publish(self.snapshot(topics, default_stale, broker, getattr(sub, "refused", []), sub.dropped,
                                              weather.facts(default_stale)))
                    last, dirty = now, False
        finally:
            await sub.close()

    def snapshot(self, topics: Topics, default_stale: float, broker: str, refused: list[str], dropped: int = 0,
                 weather: Mapping[str, Any] | None = None) -> Snapshot:
        rows = topics.rows(default_stale)
        items = tuple(Item(f"topic/{r['topic']}", r["name"], Severity.parse(r["severity"]),
                           (f"{r['value']}{(' ' + r['unit']) if r['unit'] else ''}" if r["value"] else "")
                           + (f" ({r['why']})" if r["why"] and r["value"] else r["why"]),
                           labels={"kind": "topic", "topic": r["topic"]}) for r in rows)
        bad = sum(1 for r in rows if r["state"] not in ("ok", "info"))
        facts = {"topics": rows, "total": len(rows), "bad": bad, "broker": broker, "ignored": topics.ignored,
                 "refused": len(refused), "dropped": dropped,
                 "summary": f"{len(rows)} topic{'' if len(rows) == 1 else 's'}" + (f", {bad} not fine" if bad else "")}
        if weather:
            facts.update(weather)
            if not rows:
                facts["summary"] = "weather values"
        return Snapshot(items=items, facts=facts)

    async def test(self, ctx: Context) -> str:
        topics, mapped = self._rules(ctx)
        rules = topics + mapped
        sub = await self._open(ctx, rules)
        try:
            seen: set[str] = set()
            end = time.monotonic() + min(float(ctx.config.get("timeout") or 10), 3.0)
            while time.monotonic() < end and len(seen) < 200:
                m = await sub.next(max(0.05, end - time.monotonic()))
                if m is not None and any(topic_matches(r["filter"], m[0]) for r in rules):
                    seen.add(m[0])
        finally:
            await sub.close()
        return f"connected to {sub.host}:{sub.port}; {len(seen)} topic{'' if len(seen) == 1 else 's'} sent a message in 3 s"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _fg(r: Mapping[str, Any], stale: bool) -> int:
    if stale:
        return C_GREY
    return STATE_WORD.get(r["state"], ("?", C_GREY))[1]


def _value(r: Mapping[str, Any]) -> str:
    if not r["value"]:
        return "-"
    return r["value"] + ((" " + r["unit"]) if r["unit"] else "")


class ListWidget:
    """One row per topic: name, value, state, age; the worst first."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("topics")
        if not rows:
            notice(canvas, view, "no topics yet" if rows is not None else "no data")
            return
        stale = view.status.state.value != "fresh"
        cols = (Column("TOPIC", 8, 9, max_width=40), Column("VALUE", 5, 10, "r", max_width=24), Column("STATE", 4, 8),
                Column("AGE", 3, 4, "r"))
        cells = []
        for r in rows:
            word, _ = STATE_WORD.get(r["state"], ("?", C_GREY))
            age = fmt_age(view.now - r["ts"]) if r["ts"] else "-"
            cells.append((Cell(r["name"], C_GREY if stale else C_WHITE), Cell(_value(r), _fg(r, stale), True),
                          Cell("STALE" if stale else word, _fg(r, stale), True), Cell(age, C_DIM)))
        draw_table(canvas, cols, cells, hide_empty=False)


class TileWidget:
    """KPI tiles, one per topic (box option ``topic: <name or topic>`` shows one), with a trend line when it fits."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.topic = str((options or {}).get("topic") or "")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = _pick(view.facts.get("topics"), self.topic)
        if not rows:
            notice(canvas, view, "no data" if not self.topic else "no such topic")
            return
        stale = view.status.state.value != "fresh"
        tiles = []
        for r in rows:
            num = "" if r["number"] is None else r["value"]
            tiles.append(KpiTile(r["name"], _value(r), _fg(r, stale), number=num, unit=r["unit"],
                                 series=tuple(r["history"]), dim=stale))
        draw_tile_grid(canvas, tiles)


class BigWidget:
    """One value in big digits: the box option ``topic`` (name or topic), else the worst topic."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.topic = str((options or {}).get("topic") or "")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = _pick(view.facts.get("topics"), self.topic)
        if not rows:
            notice(canvas, view, "no data" if not self.topic else "no such topic")
            return
        r = rows[0]
        stale = view.status.state.value != "fresh"
        fg = _fg(r, stale)
        canvas.text_ellipsis(0, 0, r["name"], canvas.w, C_GREY)
        text = r["value"] or "-"
        drawn = draw_big(canvas, 0, 1, text, fg, canvas.w - (len(r["unit"]) + 1 if r["unit"] else 0), canvas.h - 2) if canvas.h >= 4 else None
        if drawn:
            bw, bh = drawn
            if r["unit"] and bw + len(r["unit"]) + 1 <= canvas.w:
                canvas.text_ellipsis(bw + 1, bh, r["unit"], canvas.w - bw - 1, C_GREY)
            y = bh + 1
        else:
            canvas.text_ellipsis(0, 1, _value(r), canvas.w, fg, bold=True)
            y = 2
        if r["why"] and y < canvas.h:
            canvas.text_ellipsis(0, canvas.h - 1, r["why"], canvas.w, C_DIM)


def _pick(rows: Any, topic: str) -> list[Mapping[str, Any]]:
    if not rows:
        return []
    if not topic:
        return list(rows)
    return [r for r in rows if topic in (r["name"], r["topic"])]


MqttTopicPlugin.widgets = {"list": ListWidget, "tile": TileWidget, "big": BigWidget,
                           **wpro.widgets_for(MqttTopicPlugin.weather_fields)}   # #568 panels
ListWidget.size_hints = SizeHints((40, 3), (80, 8), None, "both")
TileWidget.size_hints = SizeHints((22, 3), (60, 8), None, "both")
BigWidget.size_hints = SizeHints((20, 4), (30, 8), (60, 14), "both")
