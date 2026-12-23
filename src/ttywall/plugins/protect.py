"""protect plugin: cameras of a UniFi Protect console through its Integration API (docs/plugins/protect.md).

Read-only by construction: every request goes through ``_get``, which can only issue GET and only for the paths in
``ALLOWED`` (meta/info, the lists of cameras, sensors, lights, locks, chimes and NVRs, one snapshot, one rtsps-stream lookup) and, for the option `events`, one WebSocket (`WS_ALLOWED`) that is only read: nothing is ever sent on it. The same API has PATCH, PTZ and a POST that creates
streams; none of them is reachable from here. Checked against Ubiquiti's published OpenAPI document (UniFi Protect
API 7.2.105); parts that are not in it are marked VERIFY."""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
from contextlib import aclosing
from typing import Any, Callable
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile, SizeHints
from ttywall.plugins._common import (C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, SEV_WORD, Cell, draw_table,
                                     fmt_age, meter_row, notice)
import ttywall.plugins._ffmpeg as _ffmpeg
from ttywall.plugins._camera import CameraWidget, describe, read_limited, snapshot_loop

BASE = "/proxy/protect/integration"
_ID = r"[A-Za-z0-9_-]{1,64}"
ALLOWED = (re.compile(r"/v1/meta/info"), re.compile(r"/v1/cameras"), re.compile(r"/v1/sensors"), re.compile(r"/v1/lights"),
           re.compile(r"/v1/nvrs"), re.compile(r"/v1/locks"), re.compile(r"/v1/chimes"),
           re.compile(rf"/v1/cameras/{_ID}/snapshot"),
           re.compile(rf"/v1/cameras/{_ID}/rtsps-stream"))
WS_ALLOWED = re.compile(r"/v1/subscribe/events")     # the one WebSocket: read only, nothing is ever sent on it
EVENT_KEEP = 200            # events kept in memory (never stored); the widget and items show fewer
EVENT_KINDS = ["ring", "smart", "motion", "sensor"]
# VERIFY: event type names of the published document (ring, cameraMotion, cameraSmartDetectZone, sensor*)
EVENT_LABEL = {"ring": "doorbell ring", "cameraMotion": "motion", "sensorMotion": "motion", "lightMotion": "motion",
               "cameraSmartDetectZone": "detection", "cameraSmartDetectLine": "line crossed",
               "cameraSmartDetectLoiterZone": "loitering", "sensorWaterLeak": "leak", "sensorTamper": "tamper",
               "sensorBatteryLow": "battery low", "sensorAlarm": "alarm", "sensorOpened": "opened",
               "sensorClosed": "closed", "sensorExtremeValues": "extreme value"}
OFFLINE = {"DISCONNECTED"}
# A console answers some snapshot requests that arrive together with 500 "Unexpected error" (seen when a camera page
# starts all its cameras at once); one request at a time per console, and one retry of a 5xx after a short pause.
RETRY_STATUS = {500, 502, 504}
RETRY_WAIT = 0.5
BUSY = {"CONNECTING"}
UNAVAILABLE = {403, 404, 501}    # an extra list this console or key does not offer: skipped, not a failure
SEV_CHOICES = ["ok", "info", "warn", "crit"]


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _stat(d: Any, key: str) -> float | None:
    s = d.get(key) if isinstance(d, dict) else None
    return _num(s.get("value")) if isinstance(s, dict) else None


def _text(v: Any, n: int = 60) -> str:
    """Untrusted text from the console: printable characters only, at most `n`."""
    return "".join(ch for ch in v if ch.isprintable())[:n].strip() if isinstance(v, str) else ""


def _when(v: Any) -> float | None:
    """A time from the console as epoch seconds: epoch milliseconds or an ISO 8601 string. VERIFY the format."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            return float(v) / 1000.0 if v > 1e11 else float(v)
        except OverflowError:
            return None
    if isinstance(v, str) and v:
        from datetime import datetime, timezone
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    return None


class ProtectPlugin(Plugin):
    api = 1
    name = "protect"
    title = "UniFi Protect cameras"
    category = "cameras"
    page_scenes = ("cameras",)
    summary = "UniFi Protect: cameras (pictures), sensors, lights and NVR status."
    keywords = ('ubiquiti', 'cctv', 'nvr', 'video')
    default_interval = 30.0
    requires = ("ffmpeg",)  # only for `stream` other than off; snapshots work without
    requires_when = {"ffmpeg": {"field": "stream", "pattern": "^(low|medium|high)$"}}
    secrets = {"api_key": "Protect API key (X-API-KEY). VERIFY: the key may not be limitable to read-only; ttywall only sends GETs"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Console URL",
                    "description": "https://console.example.net (the self-signed certificate: pin it with `fingerprint`)",
                    "x-ttywall": {"order": 1, "group": "Connection"}},
            "high_quality": {"type": "boolean", "default": False, "title": "High quality snapshots",
                             "description": "Ask for the full resolution snapshot (larger, slower)",
                             "x-ttywall": {"order": 2, "group": "Pictures"}},
            "stream": {"enum": ["off", "low", "medium", "high"], "default": "off", "title": "Live stream",
                       "description": "off: snapshots. Otherwise ffmpeg reads this RTSPS stream (VERIFY on a console)",
                       "x-ttywall": {"order": 3, "group": "Pictures", "advanced": True}},
            "cameras": {"type": "array", "items": {"type": "string"}, "maxItems": 64, "title": "Only these cameras",
                        "description": "Camera names or ids, one per line (empty: all)",
                        "x-ttywall": {"order": 4, "group": "Selection"}},
            "sensors": {"type": "boolean", "default": True, "title": "Sensors",
                        "description": "Read the sensors (battery, leak, door/window, temperature, humidity, light)",
                        "x-ttywall": {"order": 5, "group": "Health"}},
            "lights": {"type": "boolean", "default": False, "title": "Lights",
                       "description": "Read the floodlights (connected, on/off)",
                       "x-ttywall": {"order": 6, "group": "Health"}},
            "nvr": {"type": "boolean", "default": True, "title": "NVR",
                    "description": "Read the console (name, version; load and storage when the console reports them. VERIFY)",
                    "x-ttywall": {"order": 7, "group": "Health"}},
            "offline_grace": {"type": "integer", "minimum": 0, "maximum": 86400, "default": 0, "title": "Offline grace (seconds)",
                              "description": "A camera or sensor counts as a problem only after it has been offline this long (120 suits a dead-camera alert); 0: at once",
                              "x-ttywall": {"order": 8, "group": "Problems"}},
            "storage_warn": {"type": "integer", "minimum": 0, "maximum": 100, "default": 85, "title": "NVR storage warn (%)",
                             "description": "Storage used at or above this is a warning when the console reports it (0: off)",
                             "x-ttywall": {"order": 9, "group": "Problems", "advanced": True}},
            "storage_crit": {"type": "integer", "minimum": 0, "maximum": 100, "default": 95, "title": "NVR storage critical (%)",
                             "description": "Storage used at or above this is critical (0: off)",
                             "x-ttywall": {"order": 10, "group": "Problems", "advanced": True}},
            "retention_warn_days": {"type": "number", "minimum": 0, "default": 0, "title": "Retention warn (days)",
                                    "description": "Warn when the days of video kept fall below this (0: off)",
                                    "x-ttywall": {"order": 11, "group": "Problems", "advanced": True}},
            "locks": {"type": "boolean", "default": False, "title": "Locks",
                      "description": "Read the door locks (locked/unlocked, jammed, offline)",
                      "x-ttywall": {"order": 12, "group": "Health"}},
            "chimes": {"type": "boolean", "default": False, "title": "Chimes",
                       "description": "Read the doorbell chimes (connected or offline)",
                       "x-ttywall": {"order": 13, "group": "Health"}},
            "motion_info_minutes": {"type": "integer", "minimum": 0, "maximum": 1440, "default": 0, "title": "Recent motion (minutes)",
                                    "description": "A camera with motion in the last minutes shows as info (when the console reports the time; 0: off)",
                                    "x-ttywall": {"order": 14, "group": "Problems", "advanced": True}},
            "events": {"type": "boolean", "default": False, "title": "Events",
                       "description": "Keep a list of recent doorbell rings and detections (reads the console's event WebSocket, read only; VERIFY)",
                       "x-ttywall": {"order": 16, "group": "Events"}},
            "event_kinds": {"type": "array", "items": {"type": "string", "enum": EVENT_KINDS}, "uniqueItems": True, "default": ["ring", "smart"],
                            "title": "Event kinds",
                            "description": "ring: doorbell; smart: person, vehicle, animal, package; motion; sensor: door, leak, tamper",
                            "x-ttywall": {"order": 17, "group": "Events"}},
            "events_minutes": {"type": "integer", "minimum": 1, "maximum": 10080, "default": 60, "title": "Event age (minutes)",
                               "description": "An event is shown for this long",
                               "x-ttywall": {"order": 18, "group": "Events"}},
            "events_max": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20, "title": "Events shown",
                           "description": "At most this many events as items",
                           "x-ttywall": {"order": 19, "group": "Events", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity overrides",
                         "properties": {
                             "camera_offline": {"enum": SEV_CHOICES, "default": "warn", "title": "Camera offline"},
                             "sensor_offline": {"enum": SEV_CHOICES, "default": "warn", "title": "Sensor or light offline"},
                             "battery_low": {"enum": SEV_CHOICES, "default": "warn", "title": "Sensor battery low"},
                             "leak": {"enum": SEV_CHOICES, "default": "crit", "title": "Leak detected"},
                             "tamper": {"enum": SEV_CHOICES, "default": "warn", "title": "Sensor tampering"},
                             "not_recording": {"enum": SEV_CHOICES, "default": "info", "title": "Camera connected but not recording"},
                             "update_available": {"enum": SEV_CHOICES, "default": "info", "title": "Camera firmware update available"},
                             "disk_failed": {"enum": SEV_CHOICES, "default": "crit", "title": "NVR disk failed"},
                             "lock_jammed": {"enum": SEV_CHOICES, "default": "warn", "title": "Lock jammed"},
                             "event": {"enum": SEV_CHOICES, "default": "info", "title": "Events (rings, detections)"}},
                         "x-ttywall": {"order": 15, "group": "Problems", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._stream_urls: list[str] = []
        self._down_since: dict[str, float] = {}   # key -> when first seen offline (grace period)
        self._snap_lock = asyncio.Lock()     # one snapshot request at a time to this console
        self._events: dict[str, dict[str, Any]] = {}    # id -> {type, kind, device, at, smart}; memory only
        self._names: dict[str, str] = {}      # device id -> name, for the events
        self._wake = asyncio.Event()

    # -- requests: GET only, four paths --

    async def _get(self, ctx: Context, path: str, params: dict[str, str] | None = None) -> Any:
        if not any(p.fullmatch(path) for p in ALLOWED):
            raise ValueError("path is not allowed")      # a programming error; nothing is sent
        key = ctx.secret("api_key", required=True)
        base = str(ctx.config["url"]).rstrip("/") + BASE
        return ctx.http().get(base + path, params=params, headers={"X-API-KEY": key or ""}, allow_redirects=False)

    async def _json(self, ctx: Context, path: str) -> Any:
        async with await self._get(ctx, path) as r:
            self._check(r.status)
            return await r.json(content_type=None)

    @staticmethod
    def _check(status: int) -> None:
        if status in (401, 403):
            raise AuthError("Protect rejected the API key")    # VERIFY: 401/403 for a bad key
        if status == 429:
            raise ConnectionError("Protect is rate limiting the requests")
        if status == 503:
            raise ConnectionError("the camera is offline")
        if status != 200:
            raise ConnectionError(f"Protect answered HTTP {status}")

    def _keep(self, ctx: Context, cam: dict[str, Any]) -> bool:
        want = [str(x).strip().lower() for x in (ctx.config.get("cameras") or [])]
        return not want or str(cam.get("id", "")).lower() in want or str(cam.get("name") or "").lower() in want

    async def _cameras(self, ctx: Context) -> list[dict[str, Any]]:
        data = await self._json(ctx, "/v1/cameras")
        if not isinstance(data, list):
            raise ConnectionError("Protect gave an unexpected camera list")
        return [c for c in data if isinstance(c, dict) and re.fullmatch(_ID, str(c.get("id", ""))) and self._keep(ctx, c)]

    # -- the source --

    async def _optional(self, ctx: Context, path: str) -> list[dict[str, Any]] | None:
        """A list the console may not offer (older version, key without the right): None then, never a failure."""
        async with await self._get(ctx, path) as r:
            if r.status in UNAVAILABLE:
                return None
            self._check(r.status)
            data = await r.json(content_type=None)
        if not isinstance(data, list):
            return None
        return [x for x in data if isinstance(x, dict) and re.fullmatch(_ID, str(x.get("id", "")))]

    @staticmethod
    def _sev(ctx: Context, name: str, default: str) -> Severity:
        return Severity.parse((ctx.config.get("severity") or {}).get(name, default))

    def _is_down(self, ctx: Context, key: str, down: bool) -> bool:
        """True when `down` has lasted longer than `offline_grace` seconds."""
        if not down:
            self._down_since.pop(key, None)
            return False
        since = self._down_since.setdefault(key, self._now())
        return self._now() - since >= float(ctx.config.get("offline_grace") or 0)

    def _camera_items(self, ctx: Context, cams: list[dict[str, Any]], facts: dict[str, Any]) -> list[Item]:
        sev = self._sev(ctx, "camera_offline", "warn")
        items: list[Item] = []
        for c in cams:
            cid, name = str(c["id"]), str(c.get("name") or c["id"])[:60]
            state = str(c.get("state", ""))
            facts[f"camera/{cid}/name"] = name
            facts[f"camera/{cid}/state"] = state.lower()
            # VERIFY: not in the published document; read when a console reports them
            if isinstance(c.get("isRecording"), bool):
                facts[f"camera/{cid}/recording"] = c["isRecording"]
            if isinstance(c.get("firmwareVersion"), str):
                facts[f"camera/{cid}/firmware"] = c["firmwareVersion"][:30]
            if isinstance(c.get("updateAvailable"), bool):
                facts[f"camera/{cid}/update"] = c["updateAvailable"]
            motion = _when(c.get("lastMotion", c.get("lastMotionAt")))
            if motion is not None:
                facts[f"camera/{cid}/last_motion"] = motion
            lcd = c.get("lcdMessage")    # a doorbell's current message (VERIFY: text of the published camera object)
            msg = _text(lcd.get("text")) if isinstance(lcd, dict) else ""
            if msg:
                facts[f"camera/{cid}/doorbell_message"] = msg
            gone = state in OFFLINE
            down = self._is_down(ctx, f"camera/{cid}", gone)
            sevr, detail = (sev, "offline") if down else (Severity.OK, "offline (grace)" if gone else state.lower())
            # Only a camera set to record always: with motion or detection recording, not recording is normal
            mode = (c.get("recordingSettings") or {}).get("mode") if isinstance(c.get("recordingSettings"), dict) else None
            if not gone and c.get("isRecording") is False and state == "CONNECTED" and str(mode or "").lower() == "always":
                sevr, detail = self._sev(ctx, "not_recording", "info"), "not recording"   # VERIFY fields
            if not gone and c.get("updateAvailable") is True:
                detail += ", update available"
                sevr = max(sevr, self._sev(ctx, "update_available", "info"))
            window = float(ctx.config.get("motion_info_minutes") or 0) * 60
            if not gone and window and motion is not None and 0 <= self._now() - motion <= window:
                detail += f", motion {fmt_age(self._now() - motion)} ago"
                sevr = max(sevr, Severity.INFO)
            items.append(Item(f"camera/{cid}", name, sevr, detail,
                              (self._down_since.get(f"camera/{cid}") or self._now()) if sevr >= Severity.WARN else None))
        return items

    def _sensor_items(self, ctx: Context, rows: list[dict[str, Any]], facts: dict[str, Any]) -> list[Item]:
        off, low = self._sev(ctx, "sensor_offline", "warn"), self._sev(ctx, "battery_low", "warn")
        leak, tamper = self._sev(ctx, "leak", "crit"), self._sev(ctx, "tamper", "warn")
        items: list[Item] = []
        facts["sensors"] = len(rows)
        for s in rows:
            sid, name = str(s["id"]), str(s.get("name") or s["id"])[:60]
            state = str(s.get("state", ""))
            bat = s.get("batteryStatus") if isinstance(s.get("batteryStatus"), dict) else {}
            stats = s.get("stats")
            pct, temp, hum, light = _num(bat.get("percentage")), _stat(stats, "temperature"), _stat(stats, "humidity"), _stat(stats, "light")
            facts[f"sensor/{sid}/name"] = name
            facts[f"sensor/{sid}/state"] = state.lower()
            for k, v in (("battery", pct), ("temperature", temp), ("humidity", hum), ("light", light)):
                if v is not None:
                    facts[f"sensor/{sid}/{k}"] = v
            if isinstance(s.get("isOpened"), bool):
                facts[f"sensor/{sid}/open"] = s["isOpened"]
            for k, field in (("motion_at", "motionDetectedAt"), ("open_at", "openStatusChangedAt"), ("leak_at", "leakDetectedAt")):
                t = _when(s.get(field))
                if t is not None:
                    facts[f"sensor/{sid}/{k}"] = t
            sevr, detail = Severity.OK, []
            if state in OFFLINE:
                if self._is_down(ctx, f"sensor/{sid}", True):
                    sevr, detail = off, ["offline"]
                else:
                    detail = ["offline (grace)"]
            else:
                self._is_down(ctx, f"sensor/{sid}", False)
                # VERIFY: the live leak and tamper flags are not in the published document; a past leakDetectedAt alone is history
                if s.get("isLeakDetected") is True or s.get("leakDetected") is True:
                    sevr, detail = max(sevr, leak), detail + ["LEAK"]
                if s.get("isTampered") is True or s.get("tamperingDetected") is True:
                    sevr, detail = max(sevr, tamper), detail + ["tampered"]
                if bat.get("isLow") is True:
                    sevr, detail = max(sevr, low), detail + ["battery low"]
                if s.get("isOpened") is True:
                    detail.append("open")
                if temp is not None:
                    detail.append(f"{temp:.1f} C")
                if hum is not None:
                    detail.append(f"{hum:.0f}%")
            items.append(Item(f"sensor/{sid}", name, sevr, ", ".join(detail) or state.lower(),
                              (self._down_since.get(f"sensor/{sid}") or self._now()) if sevr >= Severity.WARN else None))
        return items

    def _light_items(self, ctx: Context, rows: list[dict[str, Any]], facts: dict[str, Any]) -> list[Item]:
        off = self._sev(ctx, "sensor_offline", "warn")
        items: list[Item] = []
        for x in rows:
            lid, name = str(x["id"]), str(x.get("name") or x["id"])[:60]
            down = str(x.get("state", "")) in OFFLINE
            on = x.get("isLightOn")
            facts[f"light/{lid}/name"] = name
            if isinstance(on, bool):
                facts[f"light/{lid}/on"] = on
            items.append(Item(f"light/{lid}", name, off if down else Severity.OK,
                              "offline" if down else ("on" if on else "off" if on is False else str(x.get("state", "")).lower()),
                              self._now() if down else None))
        return items

    def _lock_items(self, ctx: Context, rows: list[dict[str, Any]], facts: dict[str, Any]) -> list[Item]:
        off, jam = self._sev(ctx, "sensor_offline", "warn"), self._sev(ctx, "lock_jammed", "warn")
        items: list[Item] = []
        for x in rows:
            kid, name = str(x["id"]), str(x.get("name") or x["id"])[:60]
            facts[f"lock/{kid}/name"] = name
            # VERIFY: OPEN, OPENING, CLOSED, CLOSING, JAMMED_WHILE_CLOSING/OPENING, FAILED_WHILE_CLOSING/OPENING, NOT_CALIBRATED, ...
            status = str(x.get("lockStatus") or "").upper()[:40]
            if status:
                facts[f"lock/{kid}/status"] = status.lower()
            if str(x.get("state", "")) in OFFLINE:
                sevr, detail = off, "offline"
            elif status.startswith(("JAMMED", "FAILED")):
                sevr, detail = jam, "jammed" if status.startswith("JAMMED") else "failed to " + ("lock" if "CLOSING" in status else "unlock")
            else:
                sevr, detail = Severity.OK, {"CLOSED": "locked", "OPEN": "unlocked"}.get(status, status.lower().replace("_", " ") or str(x.get("state", "")).lower())
            if status in ("CLOSED", "OPEN"):
                facts[f"lock/{kid}/locked"] = status == "CLOSED"
            items.append(Item(f"lock/{kid}", name, sevr, detail, self._now() if sevr >= Severity.WARN else None))
        facts["locks"] = len(rows)
        return items

    def _chime_items(self, ctx: Context, rows: list[dict[str, Any]], facts: dict[str, Any]) -> list[Item]:
        off = self._sev(ctx, "sensor_offline", "warn")
        items: list[Item] = []
        for x in rows:
            kid, name = str(x["id"]), str(x.get("name") or x["id"])[:60]
            down = str(x.get("state", "")) in OFFLINE
            facts[f"chime/{kid}/name"] = name
            items.append(Item(f"chime/{kid}", name, off if down else Severity.OK, "offline" if down else "connected",
                              self._now() if down else None))
        return items

    def _nvr_items(self, ctx: Context, facts: dict[str, Any], disks: Any) -> list[Item]:
        """Storage, retention and disk health as items, from what the console reports (all VERIFY)."""
        items: list[Item] = []
        used = facts.get("nvr/storage_used")
        if used is None and facts.get("nvr/storage_total") and facts.get("nvr/storage_used_bytes") is not None:
            used = 100.0 * facts["nvr/storage_used_bytes"] / facts["nvr/storage_total"]
            facts["nvr/storage_used"] = used
        if used is not None:
            warn, crit = int(ctx.config.get("storage_warn", 85)), int(ctx.config.get("storage_crit", 95))
            sevr = Severity.CRIT if crit and used >= crit else Severity.WARN if warn and used >= warn else Severity.OK
            items.append(Item("nvr/storage", "NVR storage", sevr, f"{used:.0f}% used", self._now() if sevr >= Severity.WARN else None))
        days, floor = facts.get("nvr/retention_days"), float(ctx.config.get("retention_warn_days") or 0)
        if days is not None and floor:
            low = days < floor
            items.append(Item("nvr/retention", "NVR retention", Severity.WARN if low else Severity.OK, f"{days:.0f} days",
                              self._now() if low else None))
        if isinstance(disks, list):
            failed_sev = self._sev(ctx, "disk_failed", "crit")
            for n, d in enumerate(x for x in disks if isinstance(x, dict)):
                label = str(d.get("name") or d.get("slot") or f"disk {n + 1}")[:40]
                state = str(d.get("state") or d.get("health") or "").lower()
                bad = d.get("healthy") is False or state in ("failed", "failure", "bad", "error", "degraded", "missing")
                facts[f"nvr/disk/{n}/state"] = state or ("failed" if bad else "ok")
                items.append(Item(f"nvr/disk/{n}", label, failed_sev if bad else Severity.OK, state or ("failed" if bad else "ok"),
                                  self._now() if bad else None))
        return items

    async def _nvr_facts(self, ctx: Context, facts: dict[str, Any]) -> list[Item]:
        async with await self._get(ctx, "/v1/meta/info") as r:
            if r.status == 200:
                info = await r.json(content_type=None)
                if isinstance(info, dict) and info.get("applicationVersion"):
                    facts["nvr/version"] = str(info["applicationVersion"])[:20]
            elif r.status in (401, 403):
                self._check(r.status)
        rows = await self._optional(ctx, "/v1/nvrs")
        if rows:
            n = rows[0]
            facts["nvr/name"] = str(n.get("name") or "")[:40]
            # VERIFY: the published document lists only id, name and doorbell settings; these are read if a console has them
            for k, field in (("cpu", "cpuLoad"), ("mem", "memoryUsage"), ("temperature", "cpuTemperature"),
                             ("storage_used", "storageUsedPercent"), ("storage_total", "storageTotalBytes"),
                             ("storage_used_bytes", "storageUsedBytes"), ("retention_days", "retentionDays")):
                v = _num(n.get(field))
                if v is not None:
                    facts[f"nvr/{k}"] = v
            # Doorbell message state (read only): the text the doorbells show now, from the NVR's doorbell settings
            ds = n.get("doorbellSettings")
            if isinstance(ds, dict):
                msg = _text(ds.get("defaultMessageText"))
                if msg:
                    facts["nvr/doorbell_default_message"] = msg
                custom = ds.get("customMessages")
                if isinstance(custom, list):
                    facts["nvr/doorbell_custom_messages"] = len(custom)
            up = _num(n.get("uptime"))
            if up is not None:
                facts["nvr/uptime"] = up
            return self._nvr_items(ctx, facts, n.get("disks", (n.get("storageInfo") or {}).get("disks")
                                                 if isinstance(n.get("storageInfo"), dict) else None))
        return []

    # -- events: a read-only WebSocket (nothing is sent) --

    @staticmethod
    def _event_kind(etype: str) -> str | None:
        if etype == "ring":
            return "ring"
        if etype.endswith("Motion"):
            return "motion"
        if "SmartDetect" in etype:
            return "smart"
        if etype.startswith("sensor"):
            return "sensor"
        return None

    def _on_event(self, ctx: Context, msg: Any) -> None:
        """One message of the events stream: {"type": "add"|"update", "item": {...}}. Untrusted input."""
        item = msg.get("item") if isinstance(msg, dict) else None
        if not isinstance(item, dict) or item.get("modelKey", "event") != "event":
            return
        eid = str(item.get("id", ""))
        if not re.fullmatch(_ID, eid):
            return
        old = self._events.get(eid) or {}       # an update may carry only the changed fields (VERIFY): merge
        etype = _text(item.get("type"), 40) or old.get("type") or ""
        kind = self._event_kind(etype)
        if kind is None or kind not in (ctx.config.get("event_kinds") or ["ring", "smart"]):
            return
        device = str(item.get("device") or old.get("device") or "")
        if not re.fullmatch(_ID, device):
            return
        at, now = _when(item.get("start")), self._now()
        if at is None or not math.isfinite(at) or at > now + 60:     # missing, NaN or in the future: kept, else now
            at = old.get("at", now)
        smart = [t for t in (_text(x, 20) for x in (item.get("smartDetectTypes") or []) if isinstance(x, str)) if t][:4] \
            if isinstance(item.get("smartDetectTypes"), list) else old.get("smart", [])
        self._events[eid] = {"type": etype, "kind": kind, "device": device, "at": at, "smart": smart}
        while len(self._events) > EVENT_KEEP:
            del self._events[min(self._events, key=lambda k: self._events[k]["at"])]
        self._wake.set()

    async def _read_events(self, ctx: Context) -> None:
        path = "/v1/subscribe/events"
        if not WS_ALLOWED.fullmatch(path):
            raise ValueError("path is not allowed")
        key = ctx.secret("api_key", required=True)
        url = str(ctx.config["url"]).rstrip("/") + BASE + path
        try:
            ws = await ctx.http().ws_connect(url, headers={"X-API-KEY": key or ""}, heartbeat=30, max_msg_size=262144)
        except Exception as e:  # noqa: BLE001
            if getattr(e, "status", None) in (401, 403):
                raise AuthError("Protect rejected the API key") from None
            raise ConnectionError(f"Protect event stream unreachable ({type(e).__name__})") from None
        async with ws:
            async for m in ws:
                if m.type.name == "TEXT":
                    try:
                        self._on_event(ctx, json.loads(m.data))
                    except (ValueError, RecursionError, OverflowError, TypeError):    # untrusted input: skip the message
                        continue
            raise ConnectionError("the Protect event stream closed")

    def _event_items(self, ctx: Context, facts: dict[str, Any]) -> list[Item]:
        window = float(ctx.config.get("events_minutes") or 60) * 60
        now = self._now()
        for k in [k for k, e in self._events.items() if now - e["at"] > window]:
            del self._events[k]
        sev = self._sev(ctx, "event", "info")
        want = ctx.config.get("event_kinds") or ["ring", "smart"]
        rows = sorted((e for e in self._events.items() if e[1]["kind"] in want), key=lambda kv: -kv[1]["at"])
        rows = [r for r in rows if r[1]["device"] in self._names or not ctx.config.get("cameras")]
        rows = rows[: int(ctx.config.get("events_max") or 20)]
        facts["events"] = len(rows)
        items: list[Item] = []
        for eid, e in rows:
            cam = self._names.get(e["device"], e["device"])
            label = ", ".join(e["smart"]) if e["smart"] else EVENT_LABEL.get(e["type"], _text(e["type"], 24).lower() or "event")
            if e["kind"] == "smart" and e["smart"]:
                label = "detected " + label
            facts[f"event/{eid}/type"] = e["type"][:40]
            facts[f"event/{eid}/camera"] = cam
            facts[f"event/{eid}/at"] = e["at"]
            facts[f"event/{eid}/label"] = label
            items.append(Item(f"event/{eid}", cam, sev, label, e["at"] if sev >= Severity.WARN else None))
        return items

    async def run(self, ctx: Context) -> None:
        reader = asyncio.create_task(self._read_events(ctx)) if ctx.config.get("events", False) else None
        try:
            await self._loop(ctx, reader)
        finally:
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)

    async def _poll(self, ctx: Context) -> tuple[list[Item], dict[str, Any]]:
        """One read of the lists (GET only)."""
        cams = await self._cameras(ctx)
        names = {str(c["id"]): _text(c.get("name")) or str(c["id"]) for c in cams}
        facts: dict[str, Any] = {}
        items = self._camera_items(ctx, cams, facts)
        if ctx.config.get("nvr", True):
            items += await self._nvr_facts(ctx, facts)
        if ctx.config.get("sensors", True):
            rows = await self._optional(ctx, "/v1/sensors")
            if rows is not None:
                names.update({str(r["id"]): _text(r.get("name")) or str(r["id"]) for r in rows if isinstance(r, dict) and "id" in r})
                items += self._sensor_items(ctx, rows, facts)   # "Only these cameras" selects cameras, not sensors
        if ctx.config.get("lights", False):
            rows = await self._optional(ctx, "/v1/lights")
            if rows is not None:
                names.update({str(r["id"]): _text(r.get("name")) or str(r["id"]) for r in rows if isinstance(r, dict) and "id" in r})
                items += self._light_items(ctx, rows, facts)
        for opt, path, fn in (("locks", "/v1/locks", self._lock_items), ("chimes", "/v1/chimes", self._chime_items)):
            if ctx.config.get(opt, False):
                rows = await self._optional(ctx, path)
                if rows is not None:
                    items += fn(ctx, rows, facts)
        self._names = names
        seen = {i.key for i in items}
        for gone_key in [k for k in self._down_since if k not in seen]:   # removed devices start their grace anew
            del self._down_since[gone_key]
        return items, facts

    async def _loop(self, ctx: Context, reader: asyncio.Task | None) -> None:
        if reader is not None:
            reader.add_done_callback(lambda _t: self._wake.set())    # a dead stream is noticed at once
        base: tuple[list[Item], dict[str, Any]] = ([], {})
        next_poll = 0.0
        while True:
            if reader is not None and reader.done():
                reader.result()                      # raises: the runtime restarts the source with back-off
                raise ConnectionError("the Protect event stream ended")
            if time.monotonic() >= next_poll:
                base = await self._poll(ctx)
                next_poll = time.monotonic() + ctx.interval
            items, facts = list(base[0]), dict(base[1])
            if reader is not None:
                items += self._event_items(ctx, facts)
            ctx.publish(Snapshot(items=tuple(items), facts=facts))
            if reader is None:
                await asyncio.sleep(ctx.interval)
                continue
            # a new event publishes at once without reading the lists again (they keep their interval);
            # events that come together are published together (at most one publish a second for events)
            self._wake.clear()
            if reader.done():                # it ended while the lists were read: its wake-up was just cleared
                continue
            try:                             # at least once a minute, so old events leave on time
                await asyncio.wait_for(self._wake.wait(), min(60.0, max(0.0, next_poll - time.monotonic())))
            except asyncio.TimeoutError:
                continue
            if not reader.done():
                await asyncio.sleep(1.0)

    async def test(self, ctx: Context) -> str:
        info = await self._json(ctx, "/v1/meta/info")
        ver = str((info or {}).get("applicationVersion", "?"))[:20]
        cams = await self._cameras(ctx)
        out = f"authenticated; Protect {ver}; {len(cams)} cameras"
        if cams:
            t0 = time.perf_counter()
            try:
                out += f"; snapshot {describe(await self._snapshot(ctx, str(cams[0]['id'])))} in {time.perf_counter() - t0:.1f} s"
            except AuthError:
                raise
            except Exception as e:  # noqa: BLE001
                out += f"; snapshot failed ({type(e).__name__})"
        return out

    # -- pictures --

    async def _snapshot(self, ctx: Context, cid: str) -> bytes:
        hq = "true" if ctx.config.get("high_quality") is True else "false"
        path = f"/v1/cameras/{quote(cid, safe='')}/snapshot"
        for attempt in range(2):
            async with self._snap_lock:
                async with await self._get(ctx, path, {"highQuality": hq}) as r:
                    if not (attempt == 0 and r.status in RETRY_STATUS):
                        self._check(r.status)
                        return await read_limited(r)
            await asyncio.sleep(RETRY_WAIT)     # outside the lock: the other cameras go on meanwhile
        raise AssertionError("unreachable")

    async def _resolve(self, ctx: Context, camera: str) -> str:
        """The camera id for an id or a name (the console's camera list is read once when a camera starts)."""
        cams = await self._cameras(ctx)
        for c in cams:
            if str(c["id"]) == camera:
                return camera
        for c in cams:
            if str(c.get("name") or "").lower() == camera.lower():
                return str(c["id"])
        if re.fullmatch(_ID, camera):
            return camera                       # not in the (filtered) list: let the console say 404
        raise ValueError("no such camera on this console")

    async def frames(self, ctx: Context, camera: str, *, interval: float):  # type: ignore[override]
        cid = await self._resolve(ctx, camera)
        level = str(ctx.config.get("stream") or "off")
        if level != "off":
            data = await self._json(ctx, f"/v1/cameras/{quote(cid, safe='')}/rtsps-stream")
            url = (data or {}).get(level) if isinstance(data, dict) else None
            if isinstance(url, str) and url.startswith(("rtsps://", "rtsp://")):
                self._stream_urls.append(url)    # carries a token: a secret, redacted from every error
                try:
                    async with aclosing(_ffmpeg.pictures(url, interval=interval,
                                                         secrets=lambda: list(self._stream_urls))) as it:
                        async for pic in it:
                            yield pic
                finally:
                    if url in self._stream_urls:
                        self._stream_urls.remove(url)
                return
        async for data in snapshot_loop(lambda: self._snapshot(ctx, cid), interval):
            yield data



# ---- widgets ---------------------------------------------------------------------------------------------------


def _sev_cell(i: Item) -> Cell:
    return Cell(SEV_WORD.get(i.severity, "?"), SEV_FG.get(i.severity, C_GREY), i.severity >= Severity.WARN)


class NvrWidget:
    """The console: name and version, load and storage meters when the console reports them, the counts of cameras
    and sensors that are offline or need attention."""

    def __init__(self, options: Any = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not view.items and not any(k.startswith("nvr/") for k in f):
            notice(canvas, view, "no data")
            return
        y = 0
        for label, key in (("cpu", "nvr/cpu"), ("mem", "nvr/mem"), ("disk", "nvr/storage_used")):
            v = f.get(key)
            if v is not None and y < canvas.h:
                meter_row(canvas, y, label, v / 100.0, f"{v:.0f}%", C_RED if v >= 90 else C_GREEN, 5, 4)
                y += 1
        cams = [i for i in view.items if i.key.startswith("camera/")]
        sens = [i for i in view.items if i.key.startswith("sensor/")]
        bad_c = sum(1 for i in cams if i.severity >= Severity.WARN)
        bad_s = sum(1 for i in sens if i.severity >= Severity.WARN)
        lines = [(f"{(f.get('nvr/name') or 'NVR')} {f.get('nvr/version', '')}".strip(), C_WHITE),
                 (f"cameras {len(cams) - bad_c} ok, {bad_c} down", C_RED if bad_c else C_GREEN)]
        if sens:
            lines.append((f"sensors {len(sens) - bad_s} ok, {bad_s} to check", C_YELLOW if bad_s else C_GREEN))
        if f.get("nvr/retention_days") is not None:
            lines.append((f"retention {f['nvr/retention_days']:.0f} days", C_WHITE))
        if f.get("nvr/uptime") is not None:
            lines.append((f"up {fmt_age(f['nvr/uptime'])}", C_GREY))
        for text, fg in lines:
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, text, canvas.w, fg)
            y += 1


class SensorsWidget:
    """Sensors and lights, worst first. Options: ``max``."""

    def __init__(self, options: Any = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.key.startswith(("sensor/", "light/"))),
                     key=lambda i: (-int(i.severity), i.title))
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no sensors" if view.items else "no data")
            return
        rows = [(_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.detail, C_GREY)) for i in its]
        draw_table(canvas, (Column("SEV", 4, 10), Column("SENSOR", 8, 9), Column("STATE", 10, 5)), rows)


class EventsWidget:
    """Recent events (doorbell rings, detections), newest first: time, camera, what. Options: ``max``."""

    def __init__(self, options: Any = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = [i for i in view.items if i.key.startswith("event/")]
        its.sort(key=lambda i: -(view.facts.get(f"{i.key}/at") or 0))
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no recent events" if view.items or "events" in view.facts else "no data")
            return
        rows = [(Cell(fmt_age(max(0.0, view.now - float(view.facts.get(f"{i.key}/at") or view.now))), C_GREY),
                 Cell(i.title, C_WHITE), Cell(i.detail, SEV_FG.get(i.severity, C_GREY))) for i in its]
        draw_table(canvas, (Column("AGO", 4, 10), Column("CAMERA", 8, 9), Column("EVENT", 10, 5)), rows)


class CamerasWidget:
    """Cameras as a table (state, recording, firmware), worst first. Options: ``max``."""

    def __init__(self, options: Any = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.key.startswith("camera/")), key=lambda i: (-int(i.severity), i.title))
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no cameras" if view.items else "no data")
            return
        rows = [(_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.detail, C_GREY)) for i in its]
        draw_table(canvas, (Column("SEV", 4, 10), Column("CAMERA", 8, 9), Column("STATE", 10, 5)), rows)


ProtectPlugin.widgets = {"camera": CameraWidget, "cameras": CamerasWidget, "events": EventsWidget, "nvr": NvrWidget, "sensors": SensorsWidget}
CamerasWidget.size_hints = SizeHints((32, 8), (60, 16), None, "both")
NvrWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
SensorsWidget.size_hints = SizeHints((32, 8), (60, 16), None, "both")
EventsWidget.size_hints = SizeHints((32, 6), (60, 16), None, "both")
