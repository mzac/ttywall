"""homeassistant plugin: Home Assistant over its WebSocket API (docs/architecture.md 1.1, 1.4).

Two roles over one connection, both read-only:

- problems: entities with the alert label (default ``ttywall-alert``) that stay unavailable, problem-class
  binary sensors that are on, values past thresholds, low batteries, pending updates;
- display: entities with the display label (default ``ttywall``), listed ids/globs, shown by the widgets.

Only ``subscribe_entities`` (limited to the selected ids), registry list commands, history reads at
start (sparklines; the mapped pressure sensors) and ``weather.get_forecasts`` are ever sent. Facts hold state, unit, name, area and device class,
never other attributes (unless listed in ``attributes``).
"""

from __future__ import annotations

import asyncio
import fnmatch
import itertools
import json
import math
import os
import re
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit, urlunsplit

import aiohttp

import ttywall.plugins._weather as wx
from ttywall.core import wxunits
from ttywall.render import boxunits
import ttywall.plugins._weather_pro as wpro
from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot,
                                SourceView, TermProfile)
from ttywall.plugin_api import SizeHints
from ttywall.plugins._camera import CameraWidget
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, KpiTile,
                                     ProblemsWidget, bar, draw_big, draw_table, draw_tile_grid, fmt_age, fmt_stamp, temp_colour,
                                     local_dt, notice, read_since, sanitize, shorten_labels, spark, write_since)

PROBLEM_CLASSES = {"problem", "moisture", "smoke", "gas", "safety", "tamper", "carbon_monoxide"}
BINARY_WORDS: dict[str, tuple[str, str]] = {  # device class -> (on, off)
    "door": ("open", "closed"), "window": ("open", "closed"), "garage_door": ("open", "closed"),
    "opening": ("open", "closed"), "moisture": ("wet", "dry"), "occupancy": ("occupied", "clear"),
    "motion": ("motion", "clear"), "presence": ("home", "away"), "smoke": ("smoke", "clear"),
    "gas": ("gas", "clear"), "carbon_monoxide": ("CO", "clear"), "problem": ("problem", "ok"),
    "safety": ("unsafe", "safe"), "tamper": ("tampered", "ok"), "battery": ("low", "ok"),
    "connectivity": ("connected", "disconnected"), "lock": ("unlocked", "locked"),
    "cold": ("cold", "normal"), "heat": ("hot", "normal"), "running": ("running", "stopped"),
}
NUMERIC_DOMAINS = {"sensor", "number", "input_number", "counter"}
DOWN = {"unavailable", "unknown"}
# weather data contract fields a sensor entity can fill (option weather_sensors, docs/weather-contract.md) -> form title
WEATHER_SENSOR_FIELDS = {
    "temperature": "Temperature", "feels_like": "Feels like", "dew_point": "Dew point", "humidity": "Humidity",
    "pressure": "Pressure (sea level)", "pressure_station": "Pressure (station)", "wind": "Wind speed",
    "wind_gust": "Wind gust", "wind_lull": "Wind lull", "wind_dir": "Wind direction", "rain_rate": "Rain rate",
    "rain_today": "Rain today", "rain_yesterday": "Rain yesterday", "rain_month": "Rain this month",
    "rain_year": "Rain this year", "uv": "UV index", "solar": "Solar radiation", "illuminance": "Illuminance",
    "lightning_count": "Lightning strikes (last hour)", "lightning_dist": "Lightning distance",
    "visibility": "Visibility", "cloud_cover": "Cloud cover"}
PRESSURE_WINDOW = 3 * 3600.0  # the WMO pressure tendency compares now with 1.5 and 3 hours ago
PRESSURE_SAMPLES = 2000       # per mapped pressure sensor; a chattier one simply has no tendency
HPA_PER = {"hpa": 1.0, "mbar": 1.0, "mb": 1.0, "kpa": 10.0, "pa": 0.01, "inhg": 33.8639, "mmhg": 1.33322}
# units of a duration sensor (a UPS runtime) in seconds, for the strip text
_DURATION_UNITS = {"s": 1, "min": 60, "h": 3600, "d": 86400}
CAMERA_ID = re.compile(r"camera\.[a-z0-9_]+")
CAMERA_NAME_REFRESH = 600.0  # seconds between re-reads of a registry-less camera's friendly name
STATE_BODY_LIMIT = 256 * 1024  # one entity state read for a camera caption
log = logging.getLogger("ttywall.plugin.homeassistant")
# Set by the application: called with an event shaped like ``core.timers.Event`` (bell=True) when a timer.* entity runs out (#442).
TIMER_BELL_HOOK: Callable[[Any], None] | None = None
TIMER_END_SLACK = 5.0  # an active -> idle change this close to (or after) the end is "finished"; earlier is a cancel
BASE_ATTRS = ("friendly_name", "unit_of_measurement", "device_class")
DOMAIN_ATTRS = {
    "climate": ("current_temperature", "temperature", "current_humidity", "hvac_action"),
    "weather": ("temperature", "humidity", "wind_speed", "temperature_unit", "wind_speed_unit"),
    "update": ("installed_version", "latest_version"),
    "timer": ("duration", "remaining", "finishes_at"),
    "input_datetime": ("has_date", "has_time", "timestamp"),
    # for the nowplaying source (#824); entity_picture is never kept
    "media_player": ("media_title", "media_artist", "media_album_name", "media_duration", "media_position",
                     "media_position_updated_at"),
}
RING_DEDUPE = 30.0  # seconds: the timer.finished event and the active -> idle change of one end ring once
EVENTS_REGISTRY = ("entity_registry_updated", "device_registry_updated", "area_registry_updated",
                   "label_registry_updated")
THRESHOLD_RE = re.compile(r"^\s*(\S+)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)\s+(warn|crit)\s*$")
MIN_PUBLISH = 0.25  # seconds between snapshots
SPARK_LEN = 60
SPARK_GAP = 60.0  # seconds between samples kept for sparklines


class HAError(RuntimeError):
    """A command was answered with ``success: false``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def ws_url(url: str) -> str:
    """``http(s)://host:8123`` -> ``ws(s)://host:8123/api/websocket`` (a path ending in ``websocket`` is kept)."""
    p = urlsplit(url.strip())
    scheme = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}.get(p.scheme)
    if scheme is None or not p.netloc:
        raise ValueError("url must be http(s)://host[:port] or ws(s)://host[:port]")
    path = p.path.rstrip("/")
    if not path.endswith("websocket"):
        path += "/api/websocket"
    return urlunsplit((scheme, p.netloc, path, "", ""))


@dataclass(frozen=True)
class Threshold:
    pattern: str
    op: str
    value: float
    severity: Severity

    def violated(self, v: float) -> bool:
        return {">": v > self.value, ">=": v >= self.value, "<": v < self.value, "<=": v <= self.value}[self.op]


def parse_threshold(text: str) -> Threshold:
    m = THRESHOLD_RE.match(text)
    if not m:
        raise ValueError(f"bad threshold {text!r}: use '<entity or glob> <|<=|>|>= <number> warn|crit'")
    return Threshold(m.group(1), m.group(2), float(m.group(3)), Severity.parse(m.group(4)))


def _num(s: Any) -> float | None:
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def fmt_num(v: float, precision: int | None = None) -> str:
    if precision is not None:
        return f"{v:.{max(0, precision)}f}"
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) or abs(v) < 1e15 else str(v)


def _hms(v: Any) -> float | None:
    """HA's ``H:MM:SS`` duration attribute -> seconds."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.fullmatch(r"\s*(?:(\d+):)?(\d{1,2}):(\d{2})(?:\.\d+)?\s*", str(v or ""))
    return None if not m else int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def _iso_epoch(v: Any) -> float | None:
    """An ISO 8601 timestamp with a zone -> epoch seconds (None when it has none or is not one)."""
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.timestamp() if d.tzinfo else None


def _domain(eid: str) -> str:
    return eid.partition(".")[0]


@dataclass
class _State:
    state: str = "unknown"
    attrs: dict[str, Any] = field(default_factory=dict)
    changed: float = 0.0


@dataclass
class _Reg:
    """What the registries say, reduced to what selection needs."""

    labels: dict[str, str] = field(default_factory=dict)  # label_id -> name
    areas: dict[str, str] = field(default_factory=dict)
    device_area: dict[str, str | None] = field(default_factory=dict)
    entities: dict[str, dict[str, Any]] = field(default_factory=dict)  # eid -> {labels, area, name, precision}

    def area_of(self, eid: str) -> str:
        e = self.entities.get(eid)
        if not e:
            return ""
        return self.areas.get(e["area"] or "", "") or ""


class _Conn:
    """One WebSocket connection: ids, request/response matching, subscription dispatch."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self.ws = ws
        self._ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future] = {}
        self.subs: dict[int, Callable[[Mapping[str, Any]], None]] = {}
        self.wake = asyncio.Event()
        self.last_rx = time.monotonic()

    async def send(self, payload: dict[str, Any]) -> int:
        i = next(self._ids)
        await self.ws.send_str(json.dumps({"id": i, **payload}))
        return i

    async def call(self, payload: dict[str, Any], timeout: float = 30.0) -> Any:
        fut = asyncio.get_running_loop().create_future()
        i = next(self._ids)
        self.pending[i] = fut
        await self.ws.send_str(json.dumps({"id": i, **payload}))
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(i, None)

    async def subscribe(self, payload: dict[str, Any], handler: Callable[[Mapping[str, Any]], None]) -> int:
        fut = asyncio.get_running_loop().create_future()
        i = next(self._ids)
        self.pending[i] = fut
        self.subs[i] = handler
        await self.ws.send_str(json.dumps({"id": i, **payload}))
        try:
            await asyncio.wait_for(fut, 30.0)
        except BaseException:
            self.subs.pop(i, None)
            raise
        finally:
            self.pending.pop(i, None)
        return i

    async def read_loop(self) -> None:
        try:
            while True:
                msg = await self.ws.receive()
                if msg.type != aiohttp.WSMsgType.TEXT:
                    raise ConnectionError("connection to Home Assistant closed")
                self.last_rx = time.monotonic()
                data = json.loads(msg.data)
                mid = data.get("id")
                t = data.get("type")
                if t == "result":
                    fut = self.pending.get(mid)
                    if fut is not None and not fut.done():
                        if data.get("success"):
                            fut.set_result(data.get("result"))
                        else:
                            err = data.get("error") or {}
                            fut.set_exception(HAError(str(err.get("code", "error")), str(err.get("message", ""))[:120]))
                elif t == "event":
                    h = self.subs.get(mid)
                    if h is not None:
                        h(data.get("event") or {})
                        self.wake.set()
        except BaseException as e:
            cancelled = isinstance(e, asyncio.CancelledError)
            err = (e if isinstance(e, ConnectionError) else
                   ConnectionError("connection to Home Assistant lost" if cancelled
                                   else f"bad data from Home Assistant ({type(e).__name__})"))
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(err)
            self.wake.set()
            if cancelled:
                raise
            raise err from None


# ---- the plugin ---------------------------------------------------------------------------------


def _registry_friendly_name(e: dict, dev_names: dict[str, Any]) -> str | None:
    """The friendly name Home Assistant gives an entity, from its registry entry alone: the user's name wins;
    an entity with ``has_entity_name`` is named "<device> <entity name>" (the device name alone when the
    entity has no name of its own); otherwise its original name."""
    def _s(v: Any) -> str:
        return v.strip() if isinstance(v, str) else ""
    if _s(e.get("name")):
        return _s(e.get("name"))
    own = _s(e.get("original_name"))
    if e.get("has_entity_name"):
        dev = _s(dev_names.get(str(e.get("device_id") or "")))
        if dev:
            return f"{dev} {own}" if own else dev
    return own or None


class HomeAssistantPlugin(Plugin):
    api = 1
    name = "homeassistant"
    title = "Home Assistant"
    category = "home"
    page_scenes = ("cameras", "weather", "daypicture")
    summary = "Entities and problems from Home Assistant."
    keywords = ('hass', 'sensors', 'smart home', 'automation')
    provides = ("weather",)   # from the weather_entity, see docs/weather-contract.md
    weather_fields = frozenset({
        "temperature", "feels_like", "dew_point", "humidity", "pressure", "wind", "wind_gust", "wind_dir", "uv",
        "visibility", "cloud_cover", "condition", "condition_code", "temp_high", "temp_low", "hourly", "daily",
        *WEATHER_SENSOR_FIELDS,
        "pressure_trend", "pressure_tendency"})   # the last ones only with weather_sensors
    default_interval = 30.0
    REG_DEBOUNCE = 2.0  # seconds: a burst of registry edits is read once
    secrets = {"token": "Long-lived access token of a dedicated user"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Home Assistant URL",
                    "description": "http(s)://host:8123 (the WebSocket address is derived from it)",
                    "x-ttywall": {"order": 1}},
            "supervisor": {"type": "boolean", "default": False, "title": "Use the Supervisor's proxy",
                           "description": "Home Assistant app only, and only when the app option "
                                          "'homeassistant_via_supervisor' is on: connect through the Supervisor "
                                          "with no token of your own (broad access; the plugin stays read-only). "
                                          "The URL is then ignored",
                           "x-ttywall": {"order": 1.5, "group": "Connection", "advanced": True}},
            "display_label": {"type": "string", "default": "ttywall", "title": "Display label",
                              "description": "Entities with this label are shown by the widgets",
                              "x-ttywall": {"order": 2, "group": "Selection", "choices": "labels"}},
            "alert_label": {"type": "string", "default": "ttywall-alert", "title": "Alert label",
                            "description": "Entities with this label count as problems when they fail",
                            "x-ttywall": {"order": 3, "group": "Selection", "choices": "labels"}},
            "entities": {"type": "array", "items": {"type": "string"}, "title": "Extra entities",
                         "description": "Entity ids or globs (sensor.*_temperature) to show, besides the label",
                         "x-ttywall": {"order": 4, "group": "Selection", "choices": "entities"}},
            "strip_entities": {"type": "array", "items": {"type": "string"}, "maxItems": 4, "title": "Strip entities",
                               "description": "Up to 4 sensor entity ids for the core strip widget, such as the "
                                              "battery level and the runtime of a UPS: shown as '100% 1h'. "
                                              "A glob (sensor.ups_*) expands in sorted order; 4 in all",
                               "x-ttywall": {"order": 4.5, "group": "Display", "choices": "entities"}},
            "unavailable_after": {"type": "number", "minimum": 0, "default": 120, "title": "Unavailable after",
                                  "description": "Seconds an alert entity may be unavailable before it is a problem",
                                  "x-ttywall": {"order": 5, "group": "Problems", "unit": "s"}},
            "thresholds": {"type": "array", "items": {"type": "string"}, "title": "Thresholds",
                           "description": "One per line: 'sensor.rack_temp > 35 crit', 'sensor.*_humidity < 20 warn'",
                           "x-ttywall": {"order": 6, "group": "Problems"}},
            "battery_low": {"type": "number", "minimum": 0, "maximum": 100, "default": 15, "title": "Battery low",
                            "description": "Percent below which a labelled battery is an info item",
                            "x-ttywall": {"order": 7, "group": "Problems", "unit": "%"}},
            "updates": {"type": "boolean", "default": True, "title": "Show pending updates",
                        "description": "update.* entities that are on become info items",
                        "x-ttywall": {"order": 8, "group": "Display"}},
            "timer_bell": {"type": "boolean", "default": False, "title": "Ring the bell when a timer finishes",
                           "description": "timer.* entities shown through the timer widgets (from: this source) ring the console bell of "
                                          "displays that have a bell setting when they run out (not when cancelled; quiet hours and mute apply). "
                                          "Uses Home Assistant's timer.finished event when this user may subscribe to it (administrators only); "
                                          "a timer seen going from active to idle at its end rings too",
                           "x-ttywall": {"order": 10, "group": "Display"}},
            "timer_bell_entities": {"type": "array", "items": {"type": "string", "pattern": "^timer\\.[a-z0-9_]+$"},
                                    "title": "Only these timers ring",
                                    "description": "timer.* entity ids; empty: every timer of this source (with Ring the bell when a timer finishes)",
                                    "x-ttywall": {"order": 10, "group": "Display", "advanced": True}},
            "presence": {"type": "boolean", "default": False, "title": "Collect presence",
                         "description": "person.* states for the presence widget (visitors can see the monitor)",
                         "x-ttywall": {"order": 9, "group": "Display"}},
            "weather_entity": {"type": "string", "title": "Weather entity", "description": "weather.* entity id",
                               "x-ttywall": {"order": 10, "group": "Display", "choices": "weather"}},
            "weather_sensors": {"type": "object", "additionalProperties": False, "title": "Weather sensors",
                                "description": "Optional sensor entities (a station integrated in Home Assistant: Ecowitt, "
                                               "Davis, Netatmo, Ambient ...) for fields of the weather data contract; a "
                                               "sensor wins over the weather entity's attribute. Units come from the "
                                               "sensor's unit_of_measurement",
                                "properties": {k: {"type": "string", "pattern": "^(sensor\\.[a-z0-9_]+)?$", "title": t}
                                               for k, t in WEATHER_SENSOR_FIELDS.items()},
                                "x-ttywall": {"order": 10.5, "group": "Display", "advanced": True}},
            "weather_interval": {"type": "integer", "minimum": 300, "default": 1800, "title": "Forecast interval",
                                 "x-ttywall": {"order": 11, "group": "Display", "unit": "s", "advanced": True}},
            "energy": {"type": "object", "additionalProperties": False, "title": "Energy sensors",
                       "properties": {k: {"type": "string", "title": t} for k, t in (
                           ("power", "Power now"), ("today", "Energy today"), ("solar", "Solar power"),
                           ("battery", "Battery level"), ("grid", "Grid power"))},
                       "x-ttywall": {"order": 12, "group": "Display"}},
            "history_hours": {"type": "number", "minimum": 0, "maximum": 24, "default": 3, "title": "Sparkline history",
                              "description": "Hours read once at start to fill sparklines (0 = off)",
                              "x-ttywall": {"order": 13, "group": "Display", "unit": "h", "advanced": True}},
            "attributes": {"type": "array", "items": {"type": "string"}, "title": "Extra attributes",
                           "description": "Attribute names to keep as facts; all others are dropped",
                           "x-ttywall": {"order": 14, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity overrides",
                         "properties": {k: {"enum": ["ok", "info", "warn", "crit"], "default": d, "title": t}
                                        for k, d, t in (("unavailable", "warn", "Unavailable too long"),
                                                        ("binary_problem", "crit", "Problem-class sensor on"),
                                                        ("battery", "info", "Battery low"),
                                                        ("update", "info", "Update available"))},
                         "x-ttywall": {"order": 15, "group": "Problems", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        # friendly names of cameras shown on a page that the registry has no name for (read from the entity's
        # own state, one reader per camera, re-read every CAMERA_NAME_REFRESH s): see frames()
        self._camera_extra: dict[str, str] = {}
        self._camera_looked: set[str] = set()
        self._wake: asyncio.Event | None = None
        self._reset()

    def _reset(self) -> None:
        self._reg = _Reg()
        self._states: dict[str, _State] = {}
        self._camera_names: dict[str, str] = {}  # camera.* -> friendly name, for camera captions
        self._sel: tuple[frozenset[str], frozenset[str], frozenset[str]] = (frozenset(), frozenset(), frozenset())
        self._series: dict[str, deque[float]] = {}
        self._series_at: dict[str, float] = {}
        # (time, value) of the mapped pressure sensors over the last 3 hours, for the pressure tendency
        self._pressure: dict[str, deque[tuple[float, float | None]]] = {}
        self._forecasts: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._sub_id: int | None = None
        self._reg_due: float | None = None
        self._ha_version = ""
        self._thresholds: list[Threshold] = []
        self._timer_bell: bool | frozenset[str] = False
        self._rung: dict[str, float] = {}
        self._source_id = ""
        self._extra_attrs: tuple[str, ...] = ()
        self._since: dict[str, tuple[Severity, float]] = {}
        self._since_saved: dict[str, Any] = {}

    # -- options --

    def _opt(self, ctx: Context, name: str, default: Any) -> Any:
        v = ctx.config.get(name)
        return default if v is None else v

    def _sev(self, ctx: Context, name: str, default: str) -> Severity:
        return Severity.parse((ctx.config.get("severity") or {}).get(name, default))

    # -- connection --

    async def _connect(self, ctx: Context) -> tuple[aiohttp.ClientWebSocketResponse, _Conn]:
        if ctx.config.get("supervisor") is True:
            # the server sets TTYWALL_HA_SUPERVISOR_PROXY=1 only in Home Assistant app mode with the app option on
            token = os.environ.get("SUPERVISOR_TOKEN") if os.environ.get("TTYWALL_HA_SUPERVISOR_PROXY") == "1" else None
            if not token:
                raise AuthError("the Supervisor proxy is not enabled: turn on the app option "
                                "'homeassistant_via_supervisor' (Home Assistant app only)")
            base = (os.environ.get("TTYWALL_HA_SUPERVISOR_URL") or "http://supervisor").rstrip("/")
            url = ws_url(base + "/core/websocket")
        else:
            url = ws_url(str(ctx.config["url"]))
            token = ctx.secret("token", required=True)
        assert token is not None
        session = ctx.http()
        ws = await session.ws_connect(url, max_msg_size=32 * 1024 * 1024, heartbeat=None)
        try:
            first = await asyncio.wait_for(ws.receive_json(), 15)
            if first.get("type") == "auth_required":
                self._ha_version = str(first.get("ha_version", ""))[:20]
                await ws.send_json({"type": "auth", "access_token": token})
                reply = await asyncio.wait_for(ws.receive_json(), 15)
                if reply.get("type") == "auth_invalid":
                    raise AuthError("Home Assistant rejected the access token")
                if reply.get("type") != "auth_ok":
                    raise ConnectionError("unexpected answer to authentication")
            elif first.get("type") != "auth_ok":
                raise ConnectionError("not a Home Assistant WebSocket API")
        except BaseException:
            await ws.close()
            raise
        return ws, _Conn(ws)

    async def test(self, ctx: Context) -> str:
        ws, conn = await self._connect(ctx)
        reader = asyncio.create_task(conn.read_loop())
        try:
            labels = await conn.call({"type": "config/label_registry/list"})
            return f"authenticated; Home Assistant {self._ha_version or '?'}; {len(labels)} labels"
        except HAError as e:
            if e.code == "unauthorized":
                return f"authenticated; Home Assistant {self._ha_version or '?'}; registries not readable by this user"
            raise
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await ws.close()

    async def choices(self, ctx: Context, field: str) -> list[dict[str, Any]]:
        """Read-only lists for the web form: ``entities``, ``weather`` (weather.* entities), ``labels`` and ``areas`` (names).
        Registry and states are read once over the same connection as ``test``; nothing is subscribed or stored."""
        if field not in ("entities", "weather", "labels", "cameras", "areas"):
            raise NotImplementedError(field)
        ws, conn = await self._connect(ctx)
        reader = asyncio.create_task(conn.read_loop())
        try:
            try:
                labels = [] if field == "areas" else await conn.call({"type": "config/label_registry/list"})
                if field == "labels":
                    return [{"value": str(x.get("name") or x["label_id"]), "label": str(x.get("name") or x["label_id"]),
                             "detail": str(x["label_id"]) if x.get("name") != x["label_id"] else ""} for x in labels]
                areas = await conn.call({"type": "config/area_registry/list"})
                if field == "areas":
                    return [{"value": n, "label": n, "detail": str(x["area_id"]) if n != x["area_id"] else ""}
                            for x in sorted(areas, key=lambda a: str(a.get("name") or a["area_id"]).lower())
                            for n in [str(x.get("name") or x["area_id"])]]
                devices = await conn.call({"type": "config/device_registry/list"})
                registry = await conn.call({"type": "config/entity_registry/list"})
            except HAError as e:
                if e.code != "unauthorized":
                    raise
                if field in ("labels", "areas"):
                    return []
                labels, areas, devices, registry = [], [], [], []
            states = await conn.call({"type": "get_states"})
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await ws.close()
        lname = {str(x["label_id"]): str(x.get("name") or x["label_id"]) for x in labels}
        aname = {str(x["area_id"]): str(x.get("name") or x["area_id"]) for x in areas}
        dev = {str(x["id"]): x for x in devices}
        reg = {str(e["entity_id"]): e for e in registry if not (e.get("disabled_by") or e.get("hidden_by"))}
        off = {str(e["entity_id"]) for e in registry} - set(reg)  # disabled / hidden: not offered
        st = {str(x["entity_id"]): x for x in states if isinstance(x, dict) and "entity_id" in x and str(x["entity_id"]) not in off}
        out: list[dict[str, Any]] = []
        for eid in sorted(set(reg) | set(st)):
            domain = eid.split(".", 1)[0]
            if (field == "weather" and domain != "weather") or (field == "cameras" and domain != "camera"):
                continue
            e, s = reg.get(eid) or {}, st.get(eid) or {}
            attrs = s.get("attributes") or {}
            d = dev.get(str(e.get("device_id") or "")) or {}
            area = e.get("area_id") or d.get("area_id")
            name = e.get("name") or attrs.get("friendly_name") or e.get("original_name") or eid
            value = str(s.get("state", "")) if s else "(no state)"
            unit = attrs.get("unit_of_measurement")
            facets: dict[str, list[str]] = {"domain": [domain]}
            if area:
                facets["area"] = [aname.get(str(area), str(area))]
            if e.get("labels"):
                facets["label"] = [lname.get(str(x), str(x)) for x in e["labels"]]
            dn = d.get("name_by_user") or d.get("name")
            if dn:
                facets["device"] = [str(dn)]
            out.append({"value": eid, "label": str(name),
                        "detail": f"{eid} = {value}{' ' + str(unit) if unit else ''}"[:200],
                        "group": domain, "facets": facets})
        return out

    # -- camera pictures (plugin API 1.4) --

    def _api_base(self, ctx: Context) -> tuple[str, str]:
        """(base URL of the REST API, token): as ``_connect``, the Supervisor's proxy or the configured URL."""
        if ctx.config.get("supervisor") is True:
            token = os.environ.get("SUPERVISOR_TOKEN") if os.environ.get("TTYWALL_HA_SUPERVISOR_PROXY") == "1" else None
            if not token:
                raise AuthError("the Supervisor proxy is not enabled: turn on the app option "
                                "'homeassistant_via_supervisor' (Home Assistant app only)")
            return (os.environ.get("TTYWALL_HA_SUPERVISOR_URL") or "http://supervisor").rstrip("/") + "/core", token
        return str(ctx.config["url"]).rstrip("/"), ctx.secret("token", required=True) or ""

    async def frames(self, ctx: Context, camera: str, *, interval: float):  # type: ignore[override]
        """Pictures of one ``camera.*`` entity: ``GET /api/camera_proxy/<entity_id>`` (read-only), one every
        ``interval`` seconds (at least 1: a 4K camera needs about half a second per snapshot)."""
        if not CAMERA_ID.fullmatch(camera):
            raise ValueError("not a camera entity id (camera.name)")
        from ttywall.plugins._camera import read_limited, snapshot_loop

        async def fetch() -> bytes:
            base, token = self._api_base(ctx)
            async with ctx.http().get(f"{base}/api/camera_proxy/{camera}",
                                      headers={"Authorization": f"Bearer {token}"}, allow_redirects=False) as r:
                if r.status in (401, 403):
                    raise AuthError("Home Assistant rejected the access token")
                if r.status == 404:
                    raise ConnectionError("Home Assistant has no such camera")
                if r.status != 200:
                    raise ConnectionError(f"Home Assistant answered HTTP {r.status}")
                return await read_limited(r)

        async def read_name() -> None:
            # One targeted read of this camera's own state (never get_states): the friendly name is the
            # caption of a camera that has no registry entry and is not otherwise selected.
            try:
                base, token = self._api_base(ctx)
                async with ctx.http().get(f"{base}/api/states/{camera}", headers={"Authorization": f"Bearer {token}"},
                                          allow_redirects=False) as r:
                    if r.status != 200:
                        return
                    body = json.loads(await read_limited(r, STATE_BODY_LIMIT))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a caption is optional: never fail the picture for it
                return
            n = (body.get("attributes") or {}).get("friendly_name") if isinstance(body, dict) else None
            if isinstance(n, str) and n.strip():
                n = n.strip()[:60]
                if self._camera_extra.get(camera) != n:
                    self._camera_extra[camera] = n
                    if self._wake is not None:
                        self._wake.set()

        async def lookup_name() -> None:
            # Read now, then again every CAMERA_NAME_REFRESH s so a rename in Home Assistant shows without a
            # restart. Only one reader per camera (two displays showing it share it; the other generator takes
            # over when the reader's closes); a camera the registry names is not read.
            owner = False
            try:
                while True:
                    if not owner and camera not in self._camera_looked:
                        self._camera_looked.add(camera)
                        owner = True
                    if owner and camera not in self._camera_names:
                        await read_name()
                    await asyncio.sleep(CAMERA_NAME_REFRESH)
            finally:
                if owner:
                    self._camera_looked.discard(camera)

        # In the background: the first picture never waits for the caption's extra round trip.
        lookup = asyncio.create_task(lookup_name())
        try:
            async for data in snapshot_loop(fetch, interval):
                yield data
        finally:
            lookup.cancel()
            await asyncio.gather(lookup, return_exceptions=True)

    async def run(self, ctx: Context) -> None:
        self._reset()
        self._since = read_since(ctx)  # severity start times of threshold items survive a restart
        self._source_id = ctx.id
        self._timer_bell = self._bell_option(self._opt(ctx, "timer_bell", False), self._opt(ctx, "timer_bell_entities", []))
        self._thresholds = [parse_threshold(t) for t in self._opt(ctx, "thresholds", [])]
        ws, conn = await self._connect(ctx)
        reader = asyncio.create_task(conn.read_loop())
        self._wake = conn.wake
        try:
            await self._session(ctx, conn, reader)
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await ws.close()

    # -- registries and selection --

    async def _load_camera_names(self, conn: _Conn) -> None:
        """Fallback for the camera names when the entity registry cannot be read: the friendly names from
        ``get_states``. A failure leaves the names as they were."""
        try:
            states = await conn.call({"type": "get_states"})
        except HAError:
            return
        names: dict[str, str] = {}
        for x in states if isinstance(states, list) else []:
            eid = str(x.get("entity_id", "")) if isinstance(x, dict) else ""
            if eid.startswith("camera."):
                n = (x.get("attributes") or {}).get("friendly_name")
                if isinstance(n, str) and n.strip():
                    names[eid] = n.strip()[:60]
        self._camera_names = names

    async def _load_registry(self, ctx: Context, conn: _Conn) -> None:
        reg = _Reg()
        try:
            labels = await conn.call({"type": "config/label_registry/list"})
            areas = await conn.call({"type": "config/area_registry/list"})
            devices = await conn.call({"type": "config/device_registry/list"})
            entities = await conn.call({"type": "config/entity_registry/list"})
        except HAError as e:
            if e.code != "unauthorized":
                raise
            ctx.logger.warning("this user cannot read the registries: labels, areas and globs are unavailable; "
                               "only listed entity ids are used")
            self._reg = reg
            await self._load_camera_names(conn)
            return
        reg.labels = {str(x["label_id"]): str(x.get("name", x["label_id"])) for x in labels}
        reg.areas = {str(x["area_id"]): str(x.get("name", x["area_id"])) for x in areas}
        reg.device_area = {str(x["id"]): x.get("area_id") for x in devices}
        dev_names = {str(x["id"]): x.get("name_by_user") or x.get("name") for x in devices}
        cams: dict[str, str] = {}
        for e in entities:
            if e.get("disabled_by") or e.get("hidden_by"):
                continue
            cam = str(e.get("entity_id", ""))
            if cam.startswith("camera."):
                cn = _registry_friendly_name(e, dev_names)
                if cn:
                    cams[cam] = cn[:60]
            opts = e.get("options") or {}
            prec = None
            for dom_opts in opts.values():
                if isinstance(dom_opts, dict) and isinstance(dom_opts.get("display_precision"), int):
                    prec = dom_opts["display_precision"]
            reg.entities[str(e["entity_id"])] = {
                "labels": {str(x) for x in (e.get("labels") or [])},
                "area": e.get("area_id") or reg.device_area.get(str(e.get("device_id") or "")),
                "name": e.get("name") or e.get("original_name"),
                "precision": prec,
            }
        self._reg = reg
        self._camera_names = cams  # names come from the registry already loaded: no get_states

    def _with_label(self, ctx: Context, name: str) -> set[str]:
        want = name.strip().lower()
        if not want:
            return set()
        ids = {lid for lid, n in self._reg.labels.items() if lid.lower() == want or n.lower() == want}
        return {eid for eid, e in self._reg.entities.items() if e["labels"] & ids}

    def _select(self, ctx: Context) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
        """(display, alert, aux) entity ids."""
        known = set(self._reg.entities)
        display = self._with_label(ctx, str(self._opt(ctx, "display_label", "ttywall")))
        alert = self._with_label(ctx, str(self._opt(ctx, "alert_label", "ttywall-alert")))
        for pat in self._opt(ctx, "entities", []):
            if any(c in pat for c in "*?["):
                display |= {e for e in known if fnmatch.fnmatchcase(e, pat)}
            else:
                display.add(pat)
        for th in self._thresholds:
            if any(c in th.pattern for c in "*?["):
                alert |= {e for e in known if fnmatch.fnmatchcase(e, th.pattern)}
            else:
                alert.add(th.pattern)
        aux: set[str] = set()
        we = self._opt(ctx, "weather_entity", "")
        if we:
            aux.add(we)
        aux |= {v for v in (self._opt(ctx, "energy", {}) or {}).values() if v}
        aux |= {v for v in (self._opt(ctx, "weather_sensors", {}) or {}).values() if v}
        aux |= set(self._strip_ids(ctx, known))
        if self._opt(ctx, "updates", True):
            aux |= {e for e in known if _domain(e) == "update"}
        if self._opt(ctx, "presence", False):
            aux |= {e for e in known if _domain(e) == "person"}
        return frozenset(display), frozenset(alert), frozenset(aux - display - alert)

    async def _subscribe(self, ctx: Context, conn: _Conn) -> None:
        sel = self._select(ctx)
        if self._sub_id is not None and sel == self._sel:
            return
        self.state_drop_unselected(sel)  # on the first call: start times saved for entities no longer watched
        if self._sub_id is not None:
            try:
                await conn.call({"type": "unsubscribe_events", "subscription": self._sub_id})
            except HAError:
                pass
            conn.subs.pop(self._sub_id, None)
            self._sub_id = None
        self._sel = sel
        ids = sorted(set().union(*sel))
        if ids:
            self._sub_id = await conn.subscribe({"type": "subscribe_entities", "entity_ids": ids}, self._on_entities)

    def state_drop_unselected(self, sel: tuple[frozenset[str], ...]) -> None:
        keep = set().union(*sel)
        for eid in [e for e in self._states if e not in keep]:
            del self._states[eid]
        for d in (self._series, self._series_at, self._since):  # a returning entity starts a fresh history
            for k in [k for k in d if k not in keep]:
                del d[k]

    # -- state events (compressed format of subscribe_entities) --

    def _on_entities(self, ev: Mapping[str, Any]) -> None:
        now = self._now()
        for eid, d in (ev.get("a") or {}).items():
            st = self._states.setdefault(eid, _State())
            self._apply(eid, st, d, now)
        for eid, d in (ev.get("c") or {}).items():
            st = self._states.setdefault(eid, _State())
            was, was_end = st.state, _iso_epoch(st.attrs.get("finishes_at"))
            self._apply(eid, st, d.get("+") or {}, now)
            if st.state == "active" and was != "active":
                self._rung.pop(eid, None)  # started again: its next end rings, however soon
            if (self._bell_wants(eid) and was == "active" and st.state == "idle"
                    and was_end is not None and now >= was_end - TIMER_END_SLACK):
                self._ring(eid, st, now)
            for k in ((d.get("-") or {}).get("a") or []):
                st.attrs.pop(k, None)
        for eid in ev.get("r") or []:
            self._states.pop(eid, None)

    @staticmethod
    def _bell_option(on: Any, only: Any = ()) -> bool | frozenset[str]:
        """``timer_bell`` off: False; on: True (every timer) or the set of ``timer_bell_entities`` when that is not empty."""
        if not on:
            return False
        ids = frozenset(str(x).strip() for x in (only or ()) if str(x).strip())
        return ids or True

    def _bell_wants(self, eid: str) -> bool:
        tb = self._timer_bell
        return _domain(eid) == "timer" and (tb is True or (isinstance(tb, frozenset) and eid in tb))

    def _on_timer_finished(self, ev: Mapping[str, Any]) -> None:
        """Home Assistant's ``timer.finished`` event (a read-only subscription): the timer ran out, whatever the clocks say."""
        data = ev.get("data") or {}
        eid = str(data.get("entity_id") or "")
        if not eid or not self._bell_wants(eid):
            return
        self._ring(eid, self._states.setdefault(eid, _State()), self._now())

    def _ring(self, eid: str, st: _State, now: float) -> None:
        """A Home Assistant timer ran out (active -> idle at or after its end; a cancel before the end does not count):
        ask the displays to ring the console bell (``timer_bell``). Nothing is sent to Home Assistant."""
        hook = TIMER_BELL_HOOK
        if hook is None:
            return
        if now - self._rung.get(eid, -1e9) < RING_DEDUPE:  # the event and the state change both report one end
            return
        self._rung[eid] = now
        try:  # the same fields as ``core.timers.Event`` (plugins import only ttywall.plugin_api)
            from types import SimpleNamespace

            hook(SimpleNamespace(key=f"{self._source_id}/{eid}", source=self._source_id, id=eid, label=self._name(eid, st),
                                 kind="timer", at=now, quick=False, bell=True))
        except Exception:  # noqa: BLE001 a bell must never break the state stream
            log.exception("timer bell hook failed")

    def _apply(self, eid: str, st: _State, d: Mapping[str, Any], now: float) -> None:
        if "s" in d:
            st.state = str(d["s"])
            lc = d.get("lc") or d.get("lu")
            st.changed = float(lc) if lc else now
            self._sample(eid, st.state, now)
            self._pressure_sample(eid, st.state, st.changed)
        elif not st.changed:
            st.changed = now
        a = d.get("a")
        if isinstance(a, dict):
            st.attrs.update(self._keep(eid, a))

    def _keep(self, eid: str, attrs: Mapping[str, Any]) -> dict[str, Any]:
        names = set(BASE_ATTRS) | set(DOMAIN_ATTRS.get(_domain(eid), ())) | set(self._extra_attrs)
        return {k: v for k, v in attrs.items() if k in names}

    def _sample(self, eid: str, state: str, now: float) -> None:
        v = _num(state) if _domain(eid) in NUMERIC_DOMAINS else None
        if v is None:
            return
        if now - self._series_at.get(eid, 0.0) >= SPARK_GAP or eid not in self._series:
            self._series.setdefault(eid, deque(maxlen=SPARK_LEN)).append(v)
            self._series_at[eid] = now
        else:
            self._series[eid][-1] = v

    # -- pressure tendency --

    def _pressure_sample(self, eid: str, state: str, at: float) -> None:
        ring = self._pressure.get(eid)
        if ring is None or (ring and at <= ring[-1][0]):
            return
        ring.append((at, _num(state)))
        while len(ring) > 1 and ring[1][0] <= self._now() - PRESSURE_WINDOW:
            ring.popleft()   # keep one sample from before the window: it is the value 3 h ago

    async def _prefill_pressure(self, ctx: Context, conn: _Conn) -> None:
        """One history read of the mapped pressure sensors' last 3 hours; live states extend it."""
        sensors = self._opt(ctx, "weather_sensors", {}) or {}
        ids = sorted({v for k, v in sensors.items() if k in ("pressure", "pressure_station") and v})
        self._pressure = {e: deque(maxlen=PRESSURE_SAMPLES) for e in ids}
        if not ids:
            return
        now = self._now()
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()  # noqa: E731
        try:
            res = await conn.call({"type": "history/history_during_period", "start_time": iso(now - PRESSURE_WINDOW),
                                   "end_time": iso(now), "entity_ids": ids, "minimal_response": True,
                                   "no_attributes": True, "significant_changes_only": False})
        except (HAError, asyncio.TimeoutError):
            return
        for eid in ids:
            old = []
            for r in (res or {}).get(eid) or []:
                at = _num(r.get("lu")) if isinstance(r, dict) else None
                if at is not None:
                    old.append((float(at), _num(r.get("s"))))
            live = [x for x in self._pressure[eid] if not old or x[0] > old[-1][0]]
            self._pressure[eid] = deque(sorted(old, key=lambda x: x[0]) + live, maxlen=PRESSURE_SAMPLES)

    def _pressure_tendency(self, out: dict[str, Any], sensors: Mapping[str, str]) -> None:
        """``pressure_trend`` and ``pressure_tendency`` from the sensor behind ``pressure`` (sea level first). Left
        blank without 3 hours of history, or for a unit that cannot be put in hPa."""
        sid = sensors.get("pressure") or sensors.get("pressure_station")
        ring = self._pressure.get(sid or "")
        st = self._states.get(sid or "")
        factor = HPA_PER.get(str(out.get("pressure_unit", "")).lower())
        if not ring or st is None or factor is None or _num(st.state) is None:
            return
        if wx.unit_key(st.attrs.get("unit_of_measurement")) != wx.unit_key(out["pressure_unit"]):
            return
        now = self._now()

        def at(t: float) -> float | None:
            v = None
            for ts, x in ring:
                if ts > t:
                    break
                v = x
            return None if v is None else v * factor

        code, change = wx.tendency_from_series(at(now - PRESSURE_WINDOW), at(now - PRESSURE_WINDOW / 2),
                                               float(_num(st.state)) * factor)
        if code is None or change is None:
            return
        out.setdefault("pressure_trend", round(change / factor, 3))
        out.setdefault("pressure_tendency", code)

    # -- history and forecast --

    async def _prefill(self, ctx: Context, conn: _Conn) -> None:
        hours = float(self._opt(ctx, "history_hours", 3))
        power = {v for v in (self._opt(ctx, "energy", {}) or {}).values() if v}
        ids = [e for e in sorted(self._sel[0] | power) if _domain(e) == "sensor" and e in self._states
               and _num(self._states[e].state) is not None]
        if hours <= 0 or not ids:
            return
        now = self._now()
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()  # noqa: E731
        try:
            res = await conn.call({"type": "history/history_during_period", "start_time": iso(now - hours * 3600),
                                   "end_time": iso(now), "entity_ids": ids, "minimal_response": True,
                                   "no_attributes": True, "significant_changes_only": False})
        except (HAError, asyncio.TimeoutError):
            return
        for eid, rows in (res or {}).items():
            vals = [v for v in (_num(r.get("s")) for r in rows if isinstance(r, dict)) if v is not None]
            if len(vals) > SPARK_LEN - 1:
                step = len(vals) / (SPARK_LEN - 1)
                vals = [vals[int(i * step)] for i in range(SPARK_LEN - 1)]
            if vals:
                cur = self._series.get(eid)
                self._series[eid] = deque(vals + (list(cur)[-1:] if cur else []), maxlen=SPARK_LEN)
                self._series_at[eid] = now

    async def _fetch_forecast(self, ctx: Context, conn: _Conn) -> None:
        eid = self._opt(ctx, "weather_entity", "")
        if not eid:
            return
        for kind in ("daily", "hourly"):
            try:
                res = await conn.call({"type": "call_service", "domain": "weather", "service": "get_forecasts",
                                       "service_data": {"type": kind}, "target": {"entity_id": eid},
                                       "return_response": True})
                rows = ((res or {}).get("response") or {}).get(eid, {}).get("forecast") or []
                self._forecasts.setdefault(eid, {})[kind] = [r for r in rows[:8] if isinstance(r, dict)]
            except (HAError, asyncio.TimeoutError) as e:
                ctx.logger.debug("forecast %s unavailable: %s", kind, type(e).__name__)

    # -- facts and items --

    def _display_state(self, eid: str, st: _State) -> tuple[str, float | None]:
        """(text shown, numeric value or None)."""
        if st.state in DOWN:
            return "--", None
        dom = _domain(eid)
        if dom == "binary_sensor":
            words = BINARY_WORDS.get(str(st.attrs.get("device_class", "")))
            if words and st.state in ("on", "off"):
                return (words[0] if st.state == "on" else words[1]), None
            return st.state, None
        if dom in NUMERIC_DOMAINS:
            v = _num(st.state)
            if v is not None:
                prec = (self._reg.entities.get(eid) or {}).get("precision")
                return fmt_num(v, prec), v
        return st.state[:40], None

    def _name(self, eid: str, st: _State) -> str:
        n = st.attrs.get("friendly_name") or (self._reg.entities.get(eid) or {}).get("name") or eid
        return str(n)[:60]

    def _strip_ids(self, ctx: Context, known: Any = None) -> list[str]:
        """The ``strip_entities`` ids in order, globs (``sensor.ups_*``) expanded sorted, at most 4 in all.

        Globs match the entity registry, as in ``_select`` (so the strip shows the entities that were fetched),
        or the states while no registry is loaded."""
        if known is None:
            known = self._reg.entities or self._states
        out: list[str] = []
        for pat in self._opt(ctx, "strip_entities", []) or []:
            if not isinstance(pat, str) or not pat:
                continue
            hits = sorted(e for e in known if fnmatch.fnmatchcase(e, pat)) if any(c in pat for c in "*?[") else [pat]
            out += [e for e in hits if e not in out]
        return out[:4]

    def _strip_text(self, ctx: Context) -> str:
        """The ``strip`` fact: the ``strip_entities`` values with their units, such as ``100% 1h``."""
        bits = []
        for eid in self._strip_ids(ctx):
            st = self._states.get(eid)
            if st is None:
                continue
            text, v = self._display_state(eid, st)
            unit = str(st.attrs.get("unit_of_measurement") or "")[:8]
            secs = _DURATION_UNITS.get(unit)
            if st.state in DOWN:
                bits.append(text)  # "--", without the unit
            elif v is not None and secs:  # a runtime in s/min/h/d: compact, rounded down (1h, 25m)
                bits.append(fmt_age(v * secs))
            else:
                bits.append(f"{text}{unit}" if unit == "%" else f"{text} {unit}".strip())
        return " ".join(bits)[:40]

    def _facts(self, ctx: Context) -> dict[str, Any]:
        facts: dict[str, Any] = {f"camera/{eid}/name": n for eid, n in self._camera_extra.items()}
        facts.update({f"camera/{eid}/name": n for eid, n in self._camera_names.items()})
        display, alert, aux = self._sel
        for eid, st in self._states.items():
            p = f"entity/{eid}/"
            text, value = self._display_state(eid, st)
            facts[p + "name"] = self._name(eid, st)
            facts[p + "state"] = text
            facts[p + "domain"] = _domain(eid)
            facts[p + "role"] = "display" if eid in display else ("alert" if eid in alert else "aux")
            facts[p + "area"] = self._reg.area_of(eid)
            facts[p + "avail"] = 0 if st.state in DOWN else 1
            facts[p + "since"] = st.changed
            if st.attrs.get("unit_of_measurement"):
                facts[p + "unit"] = str(st.attrs["unit_of_measurement"])[:12]
            if st.attrs.get("device_class"):
                facts[p + "class"] = str(st.attrs["device_class"])
            lab = sorted(self._reg.labels.get(x, x) for x in (self._reg.entities.get(eid) or {}).get("labels", ()))
            if lab:
                facts[p + "labels"] = ",".join(lab)
            if value is not None:
                facts[p + "value"] = value
                ser = self._series.get(eid)
                if ser and len(ser) >= 2:
                    facts[p + "spark"] = list(ser)
            dom = _domain(eid)
            if dom == "climate":
                for k, a in (("cur_temp", "current_temperature"), ("setpoint", "temperature"),
                             ("humidity", "current_humidity")):
                    if _num(st.attrs.get(a)) is not None:
                        facts[p + k] = float(st.attrs[a])
                if st.attrs.get("hvac_action"):
                    facts[p + "action"] = str(st.attrs["hvac_action"])
            elif dom == "weather":
                for k, a in (("temp", "temperature"), ("humidity", "humidity"), ("wind", "wind_speed")):
                    if _num(st.attrs.get(a)) is not None:
                        facts[p + k] = float(st.attrs[a])
                facts[p + "temp_unit"] = str(st.attrs.get("temperature_unit", ""))[:4]
                facts[p + "wind_unit"] = str(st.attrs.get("wind_speed_unit", ""))[:6]
            elif dom == "media_player":
                for a in DOMAIN_ATTRS[dom]:
                    v = st.attrs.get(a)
                    if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                        facts[p + a] = v[:200] if isinstance(v, str) else v
            elif dom == "update":
                facts[p + "installed"] = str(st.attrs.get("installed_version", ""))[:20]
                facts[p + "latest"] = str(st.attrs.get("latest_version", ""))[:20]
            for a in self._extra_attrs:
                if a in st.attrs and isinstance(st.attrs[a], (str, int, float, bool)):
                    facts[p + "attr/" + a] = str(st.attrs[a])[:60]
        facts.update(self._weather_contract(self._opt(ctx, "weather_entity", ""),
                                            self._opt(ctx, "weather_sensors", {}) or {}))
        strip = self._strip_text(ctx)
        if strip:
            facts["strip"] = strip  # for the core strip widget
        rows = self._timer_rows(display)
        if rows:
            facts["timers"] = rows
        for eid, kinds in self._forecasts.items():
            for kind, rows in kinds.items():
                for i, r in enumerate(rows):
                    q = f"weather/{eid}/{kind}/{i}/"
                    facts[q + "dt"] = str(r.get("datetime", ""))[:35]
                    facts[q + "cond"] = str(r.get("condition", ""))[:24]
                    for k, a in (("hi", "temperature"), ("lo", "templow"), ("pop", "precipitation_probability")):
                        if _num(r.get(a)) is not None:
                            facts[q + k] = float(r[a])
        for k, eid in (self._opt(ctx, "energy", {}) or {}).items():
            st = self._states.get(eid)
            if st is not None and _num(st.state) is not None:
                facts[f"energy/{k}"] = float(st.state)
                ser = self._series.get(eid)
                if ser and len(ser) >= 2:
                    facts[f"energy/{k}_spark"] = list(ser)
                if st.attrs.get("unit_of_measurement"):
                    facts[f"energy/{k}_unit"] = str(st.attrs["unit_of_measurement"])[:8]
        return facts

    def _weather_contract(self, eid: str, sensors: Mapping[str, str] | None = None) -> dict[str, Any]:
        """The weather data contract (docs/weather-contract.md) from the ``weather_entity`` (its attributes and the
        forecasts fetched for it, in the entity's own units) and the ``weather_sensors``. Only what they have."""
        st = self._states.get(eid) if eid else None
        out = self._weather_entity_facts(eid, st) if st is not None and st.state not in DOWN else {}
        if sensors:
            self._weather_sensor_facts(out, sensors)
            self._pressure_tendency(out, sensors)
        return wx.alias({k: v for k, v in out.items() if v is not None and v != ""})   # no empty unit facts

    def _weather_sensor_facts(self, out: dict[str, Any], sensors: Mapping[str, str]) -> None:
        """Fill ``out`` from the sensor entities mapped to contract fields: a sensor's value wins over the weather
        entity's. A sensor whose unit differs from the unit of its group set by another sensor is left out (no
        conversion in a source); entity values of a group whose unit a sensor changes are dropped."""
        sensor_units: dict[str, str] = {}
        taken: dict[str, float] = {}
        for field, sid in sorted(sensors.items()):
            if field not in WEATHER_SENSOR_FIELDS or not sid:
                continue
            st = self._states.get(sid)
            v = _num(st.state) if st is not None else None
            if v is None:
                continue
            ufact = wx.FIELDS[field][0]
            if ufact:
                raw = str(st.attrs.get("unit_of_measurement") or "")
                unit = raw.replace("°", "").strip()
                if field.startswith("rain") and unit.lower().endswith("/h"):
                    unit = unit[:-2]   # rain_rate shares rain_unit (an amount per hour)
                unit = unit[:8]
                if ufact in sensor_units and wx.unit_key(sensor_units[ufact]) != wx.unit_key(unit):
                    continue
                sensor_units.setdefault(ufact, unit)
            taken[field] = v
        for ufact, unit in sensor_units.items():
            if out.get(ufact) and wx.unit_key(out[ufact]) == wx.unit_key(unit):
                continue
            for name in [n for n in out if wx.FIELDS.get(n, ("",))[0] == ufact or
                         (ufact in ("temp_unit", "rain_unit") and n in ("hourly", "daily"))]:
                del out[name]   # the entity's values are in another unit than the sensors'
            if ufact == "wind_unit" and "hourly" in out:
                out["hourly"] = wx.without_wind(out["hourly"])
            out[ufact] = unit
        out.update(taken)

    def _weather_entity_facts(self, eid: str, st: Any) -> dict[str, Any]:
        a = st.attrs
        out: dict[str, Any] = {}
        for k, attr in (("temperature", "temperature"), ("feels_like", "apparent_temperature"), ("dew_point", "dew_point"),
                        ("humidity", "humidity"), ("pressure", "pressure"), ("wind", "wind_speed"),
                        ("wind_gust", "wind_gust_speed"), ("wind_dir", "wind_bearing"), ("visibility", "visibility"),
                        ("cloud_cover", "cloud_coverage"), ("uv", "uv_index")):
            v = _num(a.get(attr))
            if v is not None:
                out[k] = float(v)
        out["temp_unit"] = {"°C": "C", "°F": "F"}.get(str(a.get("temperature_unit", "")), str(a.get("temperature_unit", ""))[:4])
        out["pressure_unit"] = str(a.get("pressure_unit", ""))[:6]
        out["wind_unit"] = {"m/s": "m/s", "km/h": "km/h", "mph": "mph", "kn": "kn"}.get(
            str(a.get("wind_speed_unit", "")), str(a.get("wind_speed_unit", ""))[:6])
        out["dist_unit"] = str(a.get("visibility_unit", ""))[:4]
        out["rain_unit"] = str(a.get("precipitation_unit", ""))[:4]
        out["condition"] = _COND.get(st.state, st.state)[:24]
        out["condition_code"] = wx.condition_from_ha(st.state)
        if st.state in ("sunny", "clear-night"):      # the only two states that say day or night
            out["is_day"] = st.state == "sunny"
        daily, hourly = [], []
        for kind, dest in (("daily", daily), ("hourly", hourly)):
            for r in (self._forecasts.get(eid, {}).get(kind) or [])[:8]:
                row: dict[str, Any] = {("date" if kind == "daily" else "time"): str(r.get("datetime", ""))[:35],
                                       "code": wx.condition_from_ha(r.get("condition"))}
                extra = () if kind == "daily" else (("feels", "apparent_temperature"), ("wind", "wind_speed"),
                                                    ("gust", "wind_gust_speed"))
                for k, attr in (("high" if kind == "daily" else "temp", "temperature"), ("low", "templow"),
                                ("pop", "precipitation_probability"), ("rain", "precipitation"), *extra):
                    v = _num(r.get(attr))
                    if v is not None and not (kind == "hourly" and k == "low"):
                        row[k] = float(v)
                if kind == "hourly" and r.get("condition") in ("sunny", "clear-night"):
                    row["is_day"] = r["condition"] == "sunny"
                dest.append(row)
        if daily:
            out["daily"] = daily
            out["temp_high"], out["temp_low"] = daily[0].get("high"), daily[0].get("low")
        if hourly:
            out["hourly"] = hourly
        return out

    def _timer_rows(self, selected: frozenset[str]) -> list[dict[str, Any]]:
        """Home Assistant's own timers as countdown rows for the ``timer`` widgets (``from: <this source>``): ``timer.*``
        entities, ``input_datetime`` with date and time, and ``sensor``s with the timestamp device class. Read-only."""
        rows: list[dict[str, Any]] = []
        for eid in sorted(selected):
            st = self._states.get(eid)
            if st is None:
                continue
            dom = _domain(eid)
            row: dict[str, Any] | None = None
            if dom == "timer":
                dur = _hms(st.attrs.get("duration"))
                if st.state == "active":
                    end = _iso_epoch(st.attrs.get("finishes_at"))
                    row = {"state": "running" if end else "idle", "end": end}
                elif st.state == "paused":
                    row = {"state": "paused", "remaining": _hms(st.attrs.get("remaining"))}
                elif st.state == "idle":
                    row = {"state": "idle"}
                if row is not None:
                    row.update(kind="timer", duration=dur)
            elif (dom == "sensor" and st.attrs.get("device_class") == "timestamp") or (
                    dom == "input_datetime" and st.attrs.get("has_date") and st.attrs.get("has_time")):
                end = _iso_epoch(st.state) if dom == "sensor" else _num(st.attrs.get("timestamp"))
                if end is not None:
                    row = {"kind": "countdown", "end": end, "state": "running" if end > self._now() else "finished"}
            if row is None:
                continue
            row.update(id=eid, key=eid, label=self._name(eid, st), role="accent", seconds=True, ha=True)
            rows.append(row)
        return rows

    def _items(self, ctx: Context) -> list[Item]:
        now = self._now()
        display, alert, aux = self._sel
        after = float(self._opt(ctx, "unavailable_after", 120))
        battery_low = float(self._opt(ctx, "battery_low", 15))
        s_unav, s_bin = self._sev(ctx, "unavailable", "warn"), self._sev(ctx, "binary_problem", "crit")
        s_bat, s_upd = self._sev(ctx, "battery", "info"), self._sev(ctx, "update", "info")
        items: list[Item] = []
        for eid in sorted(alert):
            st = self._states.get(eid)
            if st is None:
                continue
            name = self._name(eid, st)
            labels = {"entity_id": eid, "area": self._reg.area_of(eid)}
            sev, detail, since = Severity.OK, "", None
            text, value = self._display_state(eid, st)
            cls = str(st.attrs.get("device_class", ""))
            if st.state in DOWN:
                detail = f"{st.state} for {fmt_age(now - st.changed)}"
                if now - st.changed >= after:
                    sev, since = s_unav, st.changed
            elif _domain(eid) == "binary_sensor" and cls in PROBLEM_CLASSES and st.state == "on":
                sev, detail, since = s_bin, text, st.changed
            elif _domain(eid) == "binary_sensor" and cls == "battery" and st.state == "on":
                sev, detail, since = s_bat, "battery low", st.changed
            elif value is not None:
                unit = str(st.attrs.get("unit_of_measurement", ""))
                for th in self._thresholds:
                    if fnmatch.fnmatchcase(eid, th.pattern) and th.violated(value) and th.severity > sev:
                        sev, detail = th.severity, f"{text}{unit} {th.op} {fmt_num(th.value)}"
                if sev is Severity.OK and cls == "battery" and value < battery_low:
                    sev, detail = s_bat, f"battery {text}{unit}"
            if sev is Severity.OK:
                self._since.pop(eid, None)
            elif since is None:  # no upstream timestamp (thresholds): when we first saw this severity
                prev = self._since.get(eid)
                since = prev[1] if prev and prev[0] is sev else now
                self._since[eid] = (sev, since)
            items.append(Item(f"entity/{eid}", name, sev, detail, since, labels=labels))
        write_since(ctx, self._since, self._since_saved)
        for eid in sorted(aux):
            st = self._states.get(eid)
            if st is not None and _domain(eid) == "update" and st.state == "on":
                a = st.attrs
                detail = f"{a.get('installed_version', '?')} -> {a.get('latest_version', '?')}"
                items.append(Item(f"update/{eid}", self._name(eid, st), s_upd, detail[:60], st.changed,
                                  labels={"entity_id": eid}))
        return items

    # -- main loop --

    async def _session(self, ctx: Context, conn: _Conn, reader: asyncio.Task) -> None:
        self._extra_attrs = tuple(str(a) for a in self._opt(ctx, "attributes", []))
        await self._load_registry(ctx, conn)
        await self._subscribe(ctx, conn)
        for ev in EVENTS_REGISTRY:
            await conn.subscribe({"type": "subscribe_events", "event_type": ev}, self._on_registry_event)
        if self._timer_bell:
            try:  # not on Home Assistant's allow-list for non-administrators: then the active -> idle change alone rings
                await conn.subscribe({"type": "subscribe_events", "event_type": "timer.finished"}, self._on_timer_finished)
            except HAError as e:
                if e.code != "unauthorized":
                    raise
                ctx.logger.info("timer_bell: this user cannot subscribe to timer.finished; timers ring on their "
                                "active -> idle change at the end")
        await self._settle(conn)
        await self._prefill(ctx, conn)
        await self._prefill_pressure(ctx, conn)
        weather_every = float(self._opt(ctx, "weather_interval", 1800))
        tick = max(0.2, min(ctx.interval / 3, 5.0))
        next_weather = 0.0
        last_sig = None
        last_pub = 0.0
        last_keep = time.monotonic()
        dirty = True
        while True:
            wait = tick if not dirty else max(0.01, min(tick, MIN_PUBLISH - (time.monotonic() - last_pub)))
            try:
                await asyncio.wait_for(conn.wake.wait(), wait)
                dirty = True
            except asyncio.TimeoutError:
                pass
            conn.wake.clear()
            if reader.done():
                reader.result()
                raise ConnectionError("connection to Home Assistant closed")
            mono = time.monotonic()
            if self._reg_due is not None and mono >= self._reg_due:
                self._reg_due = None
                await self._load_registry(ctx, conn)
                await self._subscribe(ctx, conn)
                dirty = True
            if self._opt(ctx, "weather_entity", "") and mono >= next_weather:
                next_weather = mono + weather_every
                await self._fetch_forecast(ctx, conn)
                dirty = True
            silent = mono - conn.last_rx
            if silent > tick * 3:
                raise ConnectionError(f"no data from Home Assistant for {int(silent)}s")
            if silent > tick:
                await conn.send({"type": "ping"})
            # items depend on the clock (unavailable for > N): recompute on every wake
            if mono - last_pub >= MIN_PUBLISH:
                items, facts = self._items(ctx), self._facts(ctx)
                sig = (tuple((i.key, i.severity, i.detail) for i in items), facts)
                if sig != last_sig:
                    ctx.publish(Snapshot(items=tuple(items), facts=facts))
                    last_sig, last_pub, last_keep, dirty = sig, mono, mono, False
                    continue
                dirty = False
            if mono - last_keep >= ctx.interval / 2:
                ctx.set_status("fresh")
                last_keep = mono

    async def _settle(self, conn: _Conn) -> None:
        """Wait (briefly) for the initial state event so the first snapshot is complete."""
        if self._sub_id is None:
            return
        for _ in range(100):
            if self._states:
                return
            conn.wake.clear()
            try:
                await asyncio.wait_for(conn.wake.wait(), 0.1)
            except asyncio.TimeoutError:
                pass

    def _on_registry_event(self, ev: Mapping[str, Any]) -> None:
        if self._reg_due is None:
            self._reg_due = time.monotonic() + self.REG_DEBOUNCE  # debounce a burst of edits


# ---- widgets ------------------------------------------------------------------------------------


@dataclass
class _E:
    eid: str
    f: Mapping[str, Any]

    def get(self, k: str, d: Any = "") -> Any:
        return self.f.get(f"entity/{self.eid}/{k}", d)

    @property
    def avail(self) -> bool:
        return bool(self.get("avail", 1))

    @property
    def spark(self) -> list[float]:
        return list(self.get("spark", []) or [])


# entity ids per facts mapping, kept while the store hands out the same (immutable) mapping
_IDS_MEMO: dict[str, tuple[Any, list[str]]] = {}


def _entity_ids(view: SourceView) -> list[str]:
    frozen = isinstance(view.facts, MappingProxyType)  # a plain dict could change under the memo
    memo = _IDS_MEMO.get(view.source_id) if frozen else None
    if memo is not None and memo[0] is view.facts:
        return memo[1]
    ids = sorted({k[7:k.rfind("/")] for k in view.facts if k.startswith("entity/")})
    if frozen:
        _IDS_MEMO[view.source_id] = (view.facts, ids)
    return ids


def _entities(view: SourceView, role: str | None = None, domain: str | None = None) -> list[_E]:
    out = [_E(e, view.facts) for e in _entity_ids(view)]
    return [e for e in out if (role is None or e.get("role") == role) and (domain is None or e.get("domain") == domain)]


def _value_cell(e: _E, view: SourceView | None = None) -> Cell:
    if not e.avail:
        return Cell("--", C_DIM)
    st = e.get("state")
    if e.get("class") == "timestamp" and view is not None:
        return Cell(fmt_stamp(st, view.now, view.tz), C_WHITE, True)  # a timestamp sensor: local time, not ISO UTC
    unit = e.get("unit")
    text = f"{st} {unit}".strip() if e.get("value", None) is not None else st
    return Cell(text, C_WHITE, True)


def _filter(es: list[_E], o: Mapping[str, Any]) -> list[_E]:
    if o.get("entities"):  # the configured order is kept
        order = {e: i for i, e in enumerate(o["entities"])}
        es = sorted((e for e in es if e.eid in order), key=lambda e: order[e.eid])
    if o.get("label"):
        es = [e for e in es if str(o["label"]).lower() in str(e.get("labels")).lower().split(",")]
    if o.get("area"):
        es = [e for e in es if e.get("area").lower() == str(o["area"]).lower()]
    return es


def _names(o: Mapping[str, Any]) -> dict[str, str]:
    n = o.get("names")
    return {str(k): str(v) for k, v in n.items()} if isinstance(n, dict) else {}


def _labels(es: list[_E], o: Mapping[str, Any]) -> list[str]:
    """Names to show: the ``names`` option wins; the others lose the words they all start with."""
    ren = _names(o)
    auto = [e.get("name") for e in es if e.eid not in ren]
    short = iter(shorten_labels(auto))
    return [ren[e.eid] if e.eid in ren else next(short) for e in es]


_NAMES_SCHEMA = {"type": "object", "additionalProperties": {"type": "string"}}
_SPAN_SCHEMA = {"type": "number", "minimum": 0}


class EntitiesWidget:
    """Name / value rows of the display entities, grouped by area, with a sparkline column.

    Options: ``group`` (``area`` | ``none``), ``label``, ``area``, ``entities`` (ids; their order is kept, and
    without ``group`` the rows are not grouped), ``names`` (``{entity_id: label}``), ``spark`` (bool),
    ``min_span`` (smallest range a sparkline stretches to), ``max``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "group": {"enum": ["area", "none"], "default": "area"},
        "label": {"type": "string", "x-ttywall": {"choices": "labels"}},
        "area": {"type": "string", "x-ttywall": {"choices": "areas"}},
        "entities": {"type": "array", "items": {"type": "string"}, "x-ttywall": {"choices": "entities"}},
        "names": _NAMES_SCHEMA, "min_span": _SPAN_SCHEMA,
        "spark": {"type": "boolean", "default": True}, "max": {"type": "integer", "minimum": 1}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def _rows(self, view: SourceView) -> list[_E]:
        es = _filter(_entities(view, "display"), self.o)
        return es[: int(self.o["max"])] if self.o.get("max") else es

    def shown_items(self, view: SourceView) -> set[str]:
        return {f"entity/{e.eid}" for e in self._rows(view)}

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        es = self._rows(view)
        if not es:
            notice(canvas, view, "no entities selected" if not view.facts else "nothing matches")
            return
        explicit = bool(self.o.get("entities"))
        group = self.o.get("group", "none" if explicit else "area") == "area" and canvas.h >= 6
        label = dict(zip((e.eid for e in es), _labels(es, self.o)))
        if group:
            es.sort(key=lambda e: (e.get("area"), label[e.eid].lower() if not explicit else 0))
        elif not explicit:
            es.sort(key=lambda e: label[e.eid].lower())
        cw = min(canvas.w, 100)  # rows do not stretch across a very wide box
        show_spark = bool(self.o.get("spark", True)) and cw >= 44
        spark_w = min(20, max(8, cw // 5)) if show_spark else 0
        cells = {e.eid: _value_cell(e, view) for e in es}
        val_w = min(16, max(8, max(len(c.text) for c in cells.values())))
        name_w = max(6, cw - val_w - (spark_w + 2 if spark_w else 0) - 2)
        y, last = 0, None
        for n, e in enumerate(es):
            if y >= canvas.h:
                break
            hidden = len(es) - n
            if y >= canvas.h - 1 and hidden > 1:  # the last line says how many are left
                canvas.text_ellipsis(0, y, f"+{hidden} more", canvas.w, C_DIM)
                break
            if group and e.get("area") != last:
                last = e.get("area")
                if y > 0 and y < canvas.h - 1:
                    y += 1
                if y >= canvas.h:
                    break
                canvas.text_ellipsis(0, y, last or "(no area)", canvas.w, C_CYAN, bold=True)
                y += 1
                if y >= canvas.h:
                    break
            canvas.text_ellipsis(0, y, label[e.eid], name_w, C_GREY)
            v = cells[e.eid]
            canvas.text_ellipsis(name_w + 2, y, v.text.rjust(val_w), val_w, v.fg, bold=v.bold)
            if spark_w and e.avail:
                spark(canvas, name_w + val_w + 4, y, spark_w, e.spark, unit=e.get("unit"),
                      min_span=self.o.get("min_span"))
            elif not e.avail and canvas.w >= name_w + val_w + 8:
                canvas.text_ellipsis(name_w + val_w + 4, y, fmt_age(view.now - float(e.get("since", view.now))),
                                     8, C_DIM)
            y += 1


class TilesWidget:
    """Value tiles that fill the box (name, value, sparkline; a tile five rows tall or more shows the value in big
    digits). Options: ``entities`` (ids, in order), ``names`` (``{entity_id: label}``), ``label``, ``area``,
    ``max``, ``size`` (``auto`` | ``small`` | ``big``), ``min_span`` (sparkline floor), ``tile_width`` (smallest
    tile width, default 22)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "entities": {"type": "array", "items": {"type": "string"}, "x-ttywall": {"choices": "entities"}},
        "label": {"type": "string", "x-ttywall": {"choices": "labels"}},
        "names": _NAMES_SCHEMA, "min_span": _SPAN_SCHEMA,
        "size": {"enum": ["auto", "small", "big"], "default": "auto"},
        "tile_width": {"type": "integer", "minimum": 10},
        "area": {"type": "string", "x-ttywall": {"choices": "areas"}}, "max": {"type": "integer", "minimum": 1}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def _rows(self, view: SourceView) -> list[_E]:
        es = [e for e in _filter(_entities(view, "display"), self.o)
              if self.o.get("entities") or e.get("value", None) is not None]
        return es[: int(self.o["max"])] if self.o.get("max") else es

    def shown_items(self, view: SourceView) -> set[str]:
        return {f"entity/{e.eid}" for e in self._rows(view)}

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        es = self._rows(view)
        if not es:
            notice(canvas, view, "no numeric entities")
            return
        tiles = []
        for e, name in zip(es, _labels(es, self.o)):
            v = _value_cell(e, view)
            numeric = e.avail and e.get("value", None) is not None and e.get("class") != "timestamp"
            tiles.append(KpiTile(name, v.text, v.fg, number=str(e.get("state")) if numeric else "",
                                 unit=str(e.get("unit")) if numeric else "", series=e.spark if e.avail else (),
                                 min_span=self.o.get("min_span"), dim=not e.avail))
        draw_tile_grid(canvas, tiles, min_w=int(self.o.get("tile_width") or 22), size=str(self.o.get("size", "auto")))


_NOT_ROOMS = re.compile(r"disk|hdd|ssd|nvme|drive|cpu|gpu|core|processor|smart|battery|probe|freezer|fridge|water|pool"
                        r"|boiler|oven|cabinet|server|rack", re.I)
_OUTSIDE = ("outside", "outdoor", "outdoors", "garden", "yard")


class ClimateWidget:
    """Per area: temperature, humidity, setpoint and HVAC action. Climate entities win; a temperature sensor
    counts only when its device class is temperature and its name does not say disk, cpu, battery and the like.
    Options: ``area`` (one area), ``exclude_areas`` (default outside, outdoor, outdoors, garden, yard)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "area": {"type": "string", "x-ttywall": {"choices": "areas"}},
        "exclude_areas": {"type": "array", "items": {"type": "string"}, "x-ttywall": {"choices": "areas"}}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def _excluded(self) -> set[str]:
        ex = self.o.get("exclude_areas")
        return {str(a).lower() for a in (_OUTSIDE if ex is None else ex)}

    def _rows(self, view: SourceView) -> tuple[dict[str, dict[str, Any]], set[str]]:
        rows: dict[str, dict[str, Any]] = {}
        keys: set[str] = set()
        excluded = self._excluded()
        for e in _entities(view, "display"):
            area = e.get("area") or "(no area)"
            if self.o.get("area") and area.lower() != str(self.o["area"]).lower():
                continue
            if area.lower() in excluded:
                continue
            r = rows.setdefault(area, {})
            if e.get("domain") == "climate":
                r["temp"] = e.get("cur_temp", r.get("temp"))
                r["set"] = e.get("setpoint", None)
                r["hum"] = e.get("humidity", r.get("hum"))
                r["act"] = e.get("action", "")
                r["unit"] = e.get("unit", "") or r.get("unit", "")
                keys.add(f"entity/{e.eid}")
            elif e.get("class") in ("temperature", "humidity") and _NOT_ROOMS.search(f"{e.eid} {e.get('name')}"):
                continue
            elif e.get("class") == "temperature" and e.avail and e.get("value", None) is not None \
                    and "temp" not in r and e.get("domain") == "sensor":
                r["temp"], r["unit"] = e.get("value"), e.get("unit")
                keys.add(f"entity/{e.eid}")
            elif e.get("class") == "humidity" and e.avail and e.get("value", None) is not None and "hum" not in r:
                r["hum"] = e.get("value")
                keys.add(f"entity/{e.eid}")
        rows = {a: r for a, r in rows.items() if r.get("temp") is not None or r.get("hum") is not None}
        return rows, keys

    def shown_items(self, view: SourceView) -> set[str]:
        return self._rows(view)[1]

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows, _ = self._rows(view)
        if not rows:
            notice(canvas, view, "no climate data")
            return

        def f(v: Any, s: str = "") -> str:
            return "--" if v is None else f"{float(v):.1f}{s}"

        data = [(a, f(r.get("temp")), f(r.get("hum"), "%"), f(r.get("set")) if r.get("set") is not None else "",
                 str(r.get("act", ""))) for a, r in sorted(rows.items())]
        cols = (Column("AREA", 6, 10, max_width=20), Column("TEMP", 5, 9, "r"), Column("HUM", 4, 6, "r"),
                Column("SET", 4, 5, "r"), Column("ACTION", 6, 3))
        draw_table(canvas, cols, [(Cell(a, C_WHITE), Cell(t, C_WHITE, True), h, s, act) for a, t, h, s, act in data])


_COND = {"sunny": "Sunny", "clear-night": "Clear", "partlycloudy": "Part cloudy", "cloudy": "Cloudy",
         "rainy": "Rain", "pouring": "Heavy rain", "snowy": "Snow", "fog": "Fog", "windy": "Windy",
         "lightning": "Storm", "lightning-rainy": "Storm", "hail": "Hail", "snowy-rainy": "Sleet",
         "exceptional": "Exceptional"}


def _when(iso: str, kind: str, tz: str) -> str:
    """Forecast time in the displays' zone: ``HH:MM`` (hourly) or ``Fri 18`` (daily). A date without a time
    (``2026-12-18``) is a calendar day already and is not shifted."""
    if len(iso) <= 10:
        dt = local_dt(iso + "T12:00:00", "UTC")
    else:
        dt = local_dt(iso, tz)
    if dt is None:
        return iso[11:16] if kind == "hourly" else iso[5:10]
    return dt.strftime("%H:%M") if kind == "hourly" else dt.strftime("%a %d")


class WeatherWidget:
    """Now, the next hours and days of one ``weather.*`` entity (set ``weather_entity`` in the plugin); times are in
    the time zone of the displays (``general.timezone``). Options: ``entity``, ``units``, ``temperature_unit``,
    ``wind_unit``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "entity": {"type": "string", "x-ttywall": {"choices": "weather"}}, **boxunits.unit_options("temp", "wind")}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def shown_items(self, view: SourceView) -> set[str]:
        return set()  # the forecast has no problem items of its own

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        es = _entities(view, domain="weather")
        if self.o.get("entity"):
            es = [e for e in es if e.eid == self.o["entity"]]
        if not es:
            notice(canvas, view, "no weather entity")
            return
        e = es[0]
        cond = _COND.get(e.get("state"), e.get("state"))
        tu = e.get("temp_unit")
        wu = e.get("wind_unit")
        units = boxunits.chosen(self.o, ("temp", "wind"))
        ct = wxunits.source_conversion("temp", tu, units) if units is not None else None
        cw = wxunits.source_conversion("wind", wu, units) if units is not None else None
        tu = f"°{ct.label}" if ct is not None else tu
        wu = cw.label if cw is not None else wu

        def temp(v: Any) -> float:        # in the box's unit (the entity's without the option)
            return float(v) if ct is None else ct.v(float(v))

        now = f"{cond}" if not e.avail else f"{cond}  {temp(e.get('temp', 0)):.0f}{tu}" if e.get("temp", None) is not None else cond
        head = e.get("name") + ": " + now
        canvas.text_ellipsis(0, 0, head, canvas.w, C_WHITE, bold=True)
        if e.avail and e.get("temp", None) is not None:
            warm = f"{temp(e.get('temp', 0)):.0f}{tu}"
            cells = len(sanitize(head))  # a decomposed letter in the name takes one cell
            if cells <= canvas.w:
                canvas.text(cells - len(warm), 0, warm, temp_colour(temp(e.get("temp", 0)), tu), bold=True)
        y = 1
        if canvas.h > y and e.get("humidity", None) is not None:
            speed = float(e.get("wind", 0) or 0)
            wind = f"  wind {speed if cw is None else cw.v(speed):.0f} {wu}" if e.get("wind", None) is not None else ""
            canvas.text_ellipsis(0, y, f"humidity {float(e.get('humidity')):.0f}%{wind}", canvas.w, C_GREY)
            y += 1
        for kind, label, n in (("hourly", "next hours", 6), ("daily", "next days", 5)):
            rows = []
            for i in range(n):
                p = f"weather/{e.eid}/{kind}/{i}/"
                if p + "dt" not in view.facts:
                    break
                dt = str(view.facts[p + "dt"])
                when = _when(dt, kind, view.tz)
                hi = view.facts.get(p + "hi")
                lo = view.facts.get(p + "lo")
                rows.append((when, _COND.get(str(view.facts.get(p + "cond", "")), str(view.facts.get(p + "cond", ""))),
                             *(Cell("" if v is None else f"{temp(v):.0f}{tu}",
                                    temp_colour(None if v is None else temp(v), tu, C_GREY)) for v in (hi, lo))))
            if not rows or y >= canvas.h - 1:
                continue
            y += 1 if y < canvas.h - 2 else 0
            canvas.text_ellipsis(0, y, label, canvas.w, C_CYAN, bold=True)
            y += 1
            if canvas.w >= 40:
                sub = canvas.sub(0, y, canvas.w, canvas.h - y)
                cols = (Column("WHEN", 5, 9), Column("SKY", 6, 5, max_width=14), Column("HI", 3, 8, "r"), Column("LO", 3, 4, "r"))
                y += draw_table(sub, cols, rows, header=False)
            else:
                for r in rows:
                    if y >= canvas.h:
                        break
                    canvas.text_ellipsis(0, y, f"{r[0]} {r[2].text}", canvas.w, C_GREY)
                    y += 1


class EnergyWidget:
    """Power now, energy today, solar, battery and grid from the sensors set in ``energy`` (plugin options). With
    only ``power`` set, the power is shown big (when the box has room) with its history and recent peak."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "min_span": _SPAN_SCHEMA}}
    LABELS = (("power", "Power now"), ("today", "Energy today"), ("solar", "Solar"), ("grid", "Grid"),
              ("battery", "Battery"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def shown_items(self, view: SourceView) -> set[str]:
        return set()  # energy sensors are not problem items

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = [(label, view.facts[f"energy/{k}"], str(view.facts.get(f"energy/{k}_unit", "")), k)
                for k, label in self.LABELS if f"energy/{k}" in view.facts]
        if not rows:
            notice(canvas, view, "no energy sensors configured")
            return
        if len(rows) == 1 and rows[0][3] == "power" and canvas.h >= 3:
            self._power_only(view, canvas, rows[0])
            return
        kw = max(len(r[0]) for r in rows)
        for y, (label, v, unit, k) in enumerate(rows[: canvas.h]):
            canvas.text_ellipsis(0, y, label, kw, C_GREY)
            text = f"{v:.0f}" if abs(v) >= 100 else f"{v:.1f}"
            x = kw + 2
            x += canvas.text_ellipsis(x, y, f"{text} {unit}".strip(), max(0, canvas.w - x), C_WHITE, bold=True)
            if k == "battery" and canvas.w - x > 12:
                bar(canvas, x + 2, y, min(20, canvas.w - x - 2), v / 100.0, C_GREEN if v > 20 else C_YELLOW)

    def _power_only(self, view: SourceView, canvas: Canvas, row: tuple) -> None:
        _, v, unit, _k = row
        series = list(view.facts.get("energy/power_spark", []) or [])
        text = f"{v:.0f}" if abs(v) >= 100 else f"{v:.1f}"
        canvas.text_ellipsis(0, 0, "Power now", canvas.w, C_GREY)
        spark_row = len(series) >= 5 and canvas.h >= 5
        avail_h = canvas.h - 1 - (2 if spark_row else 0)
        unit_w = len(unit) + 1 if unit else 0
        size = draw_big(canvas, 0, 1, text, C_WHITE, canvas.w - unit_w, avail_h) if avail_h >= 3 else None
        if size:
            bw, bh = size
            if unit and bw + unit_w <= canvas.w:
                canvas.text_ellipsis(bw + 1, bh, unit, canvas.w - bw - 1, C_GREY)
            y = 1 + bh
        else:
            canvas.text_ellipsis(0, 1, f"{text} {unit}".strip(), canvas.w, C_WHITE, bold=True)
            y = 2
        if spark_row and y < canvas.h - 1:
            peak = max(series)
            pk = f"{peak:.0f}" if abs(peak) >= 100 else f"{peak:.1f}"
            canvas.text_ellipsis(0, canvas.h - 2, f"recent peak {pk} {unit}".strip(), canvas.w, C_GREY)
            spark(canvas, 0, canvas.h - 1, canvas.w, series, unit=unit, min_span=self.o.get("min_span"))


class PresenceWidget:
    """person.* home/away and occupancy sensors. Off unless the plugin option ``presence`` is true."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        people = _entities(view, domain="person")
        occ = [e for e in _entities(view, "display") if e.get("class") in ("occupancy", "motion", "presence")]
        if not people and not occ:
            notice(canvas, view, "presence is off (set presence: true)")
            return
        y = 0
        for e in people + occ:
            if y >= canvas.h:
                break
            state = e.get("state")
            home = state in ("home", "occupied", "motion")
            canvas.text_ellipsis(0, y, e.get("name"), max(4, canvas.w // 2), C_GREY)
            x = max(4, canvas.w // 2) + 2
            canvas.text_ellipsis(x, y, "--" if not e.avail else state.replace("_", " "), max(0, canvas.w - x),
                                 C_GREEN if home else C_DIM, bold=home)
            y += 1


class UpdatesWidget:
    """update.* entities with a version waiting (information only)."""

    def shown_items(self, view: SourceView) -> set[str]:
        return {i.key for i in view.items if i.key.startswith("update/")}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        ups = [i for i in view.items if i.key.startswith("update/")]
        if not ups:
            notice(canvas, view, "everything is up to date" if view.facts else "no data")
            return
        cols = (Column("NAME", 8, 9), Column("VERSION", 10, 5, max_width=30))
        draw_table(canvas, cols, [(Cell(i.title, C_WHITE), i.detail) for i in sorted(ups, key=lambda i: i.title)])


HomeAssistantPlugin.widgets = {
    "entities": EntitiesWidget, "tiles": TilesWidget, "climate": ClimateWidget, "weather": WeatherWidget,
    "energy": EnergyWidget, "presence": PresenceWidget, "updates": UpdatesWidget, "problems": ProblemsWidget,
    "camera": CameraWidget, **wpro.widgets_for(HomeAssistantPlugin.weather_fields),   # #568 panels
}


# page editor sizes in characters (docs/plugins.md, size_hints)
EntitiesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
TilesWidget.size_hints = SizeHints((24, 6), (60, 12), None, "both")
ClimateWidget.size_hints = SizeHints((24, 5), (40, 10), (80, 20), "both")
WeatherWidget.size_hints = SizeHints((24, 5), (40, 10), (80, 20), "both")
EnergyWidget.size_hints = SizeHints((24, 5), (40, 10), (80, 20), "both")
PresenceWidget.size_hints = SizeHints((24, 5), (40, 10), (80, 20), "both")
UpdatesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
