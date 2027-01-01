"""observatory plugin: the state of a telescope setup (docs/plugins/observatory.md): ASCOM Alpaca and PHD2.

**Watch only** (owner decision, issue #803): Alpaca is asked with ``GET`` and nothing else (``_alpaca``), and not one
byte is written to PHD2 (``_phd2``). Nothing here is a safety system. The site members of the telescope (latitude,
longitude, elevation) and its sidereal time are never read; the time to the meridian is worked out from where the
mount says it points (altitude, azimuth, declination) and from which way that moves while it tracks.

Facts are flat dotted keys (``mount.state``, ``guide.rms_total``, ...) so that ``value`` and ``template`` boxes can
use them. What no adapter can tell (sequence, frame statistics) is simply absent.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
import ttywall.plugins._alpaca as al
import ttywall.plugins._phd2 as _phd2
from ttywall.plugins._observatory_box import PixelGuiding, PixelPointing
from ttywall.plugins._polar import Polar
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, ProblemsWidget,
                                     draw_big, notice)

SLOW_S = 30.0
MAX_DEVICES = 16
SIDEREAL = 0.99727  # solar seconds per sidereal second
MERIDIAN_MIN_S, MERIDIAN_MAX_S = 8.0, 300.0  # the age of the earlier pointing that tells which way it moves
SEV = ("off", "info", "warn", "crit")
PIER = {0: "east", 1: "west"}
RATES = {0: "sidereal", 1: "lunar", 2: "solar", 3: "king"}
CAMERA_STATES = {0: "idle", 1: "waiting", 2: "exposing", 3: "reading", 4: "download", 5: "error"}
SHUTTER = {0: "open", 1: "closed", 2: "opening", 3: "closing", 4: "error"}
COVER = {1: "closed", 2: "moving", 3: "open", 4: "unknown", 5: "error"}  # 0: there is no cover
PREFIX = {"telescope": "mount", "camera": "camera", "focuser": "focuser", "filterwheel": "filter",
          "rotator": "rotator", "dome": "dome", "covercalibrator": "cover", "observingconditions": "conditions"}
CONDITIONS = ("cloudcover", "dewpoint", "humidity", "skybrightness", "skyquality", "skytemperature", "starfwhm",
              "temperature", "windspeed", "windgust", "rainrate")
HISTORY_POINTS = 240
DAY_HOURS = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")


def _sev(title: str, description: str, order: int) -> dict[str, Any]:
    return {"enum": list(SEV), "default": "off", "title": title, "description": description,
            "x-ttywall": {"order": order, "group": "Problems"}}


def _limit(title: str, description: str, order: int, unit: str, kind: str = "number") -> dict[str, Any]:
    return {"type": kind, "minimum": 0, "title": title, "description": description,
            "x-ttywall": {"order": order, "group": "Problems", "unit": unit}}


class Pointing:
    """The hour angle of a tracking mount from its altitude, azimuth and declination.

    ``sin H = -sin(azimuth) cos(altitude) / cos(declination)`` needs no site. It has two answers (H and 180 - H);
    while the mount tracks, H grows, so ``sin H`` grows in the upper half (|H| < 6 h) and shrinks in the lower."""

    def __init__(self) -> None:
        self.track: deque[tuple[float, float, float, float]] = deque(maxlen=128)  # t, sin H, ra h, dec deg

    def hour_angle(self, t: float, ra: float | None, dec: float | None, alt: float | None,
                   az: float | None) -> float | None:
        """Hours in (-12, 12], positive west of the meridian; None until it can be told."""
        if ra is None or dec is None or alt is None or az is None or abs(dec) > 89.0:
            self.track.clear()
            return None
        s = -math.sin(math.radians(az)) * math.cos(math.radians(alt)) / math.cos(math.radians(dec))
        if abs(s) > 1.02:
            self.track.clear()
            return None
        s = max(-1.0, min(1.0, s))
        if self.track:  # a slew, or a new target: what was seen before says nothing
            _, _, ra0, dec0 = self.track[-1]
            if abs((ra - ra0 + 12) % 24 - 12) > 0.05 or abs(dec - dec0) > 0.5:
                self.track.clear()
        while self.track and t - self.track[0][0] > MERIDIAN_MAX_S:
            self.track.popleft()
        self.track.append((t, s, ra, dec))
        t0, s0, ra0, _ = self.track[0]
        # How far the hour angle went since then: the time that passed, less a nudge in right ascension.
        moved = (t - t0) / (3600 * SIDEREAL) - ((ra - ra0 + 12) % 24 - 12)
        if t - t0 < MERIDIAN_MIN_S or abs(moved) < MERIDIAN_MIN_S / 3600 or abs(s - s0) < 1e-7:
            return None
        angle = math.degrees(math.asin(s))
        if (s < s0) == (moved > 0):
            angle = 180.0 - angle if angle >= 0 else -180.0 - angle
        return angle / 15.0


class ObservatoryPlugin(Plugin):
    api = 1
    name = "observatory"
    title = "Observatory (ASCOM Alpaca, PHD2)"
    category = "space"
    page_scenes = ("observatory",)
    summary = "Telescope mount, guiding, camera, roof and safety monitor. Watch only, no commands."
    keywords = ("astronomy", "telescope", "alpaca", "ascom", "phd2", "guiding", "mount", "dome")
    default_interval = 5.0
    secrets = {"alpaca_user": "User name, for an Alpaca server behind HTTP basic auth (optional)",
               "alpaca_password": "Password of that user (optional)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "alpaca_url": {"type": "string", "format": "uri", "title": "Alpaca server URL",
                           "description": "For example http://192.0.2.10:11111. Empty: no Alpaca devices",
                           "x-ttywall": {"order": 1}},
            "devices": {"type": "array", "maxItems": MAX_DEVICES, "title": "Devices",
                        "description": "Which devices to show, in this order. Empty: all the server lists",
                        "items": {"type": "object", "additionalProperties": False, "required": ["type"], "properties": {
                            "type": {"enum": list(al.DEVICE_TYPES), "title": "Type"},
                            "number": {"type": "integer", "minimum": 0, "default": 0, "title": "Number"},
                            "label": {"type": "string", "maxLength": 40, "title": "Name shown"}}},
                        "x-ttywall": {"order": 2}},
            "phd2_host": {"type": "string", "maxLength": 253, "title": "PHD2 host",
                          "description": "The machine PHD2 runs on. Empty: no guiding", "x-ttywall": {"order": 3}},
            "phd2_port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 4400, "title": "PHD2 port",
                          "x-ttywall": {"order": 4, "advanced": True}},
            "pixel_scale": {"type": "number", "exclusiveMinimum": 0, "title": "Guide camera pixel scale",
                            "description": "Arc seconds per pixel. Empty: guiding errors are shown in pixels",
                            "x-ttywall": {"order": 5, "unit": "arcsec/px"}},
            "rms_window": {"type": "integer", "minimum": 30, "maximum": 3600, "default": 600, "title": "Guiding window",
                           "description": "The last so many seconds make the RMS, the graph and the counts",
                           "x-ttywall": {"order": 6, "unit": "s", "advanced": True}},
            "unsafe": _sev("Not safe", "The safety monitor reports not safe (or cannot be read)", 10),
            "guide_warn": _limit("Guiding warning", "Total RMS at or above this (needs the pixel scale)", 11, "arcsec"),
            "guide_crit": _limit("Guiding critical", "Total RMS at or above this (needs the pixel scale)", 12, "arcsec"),
            "star_lost": _limit("Guide star lost", "Warning when the star has been lost this long", 13, "s", "integer"),
            "cooler_warn": _limit("Cooler power warning", "Camera cooler power at or above this", 14, "%"),
            "temp_delta_warn": _limit("Sensor temperature warning",
                                      "Sensor this far from its set point while the cooler is on", 15, "C"),
            "roof_open_by_day": _sev("Roof open by day", "Dome shutter or roof open during the day hours", 16),
            "not_tracking_while_guiding": _sev("Not tracking while guiding",
                                               "PHD2 guides but the mount says it is not tracking", 17),
            "flip_minutes": _limit("Meridian notice", "An information item this many minutes before the meridian",
                                   18, "min", "integer"),
            "day_hours": {"type": "string", "default": "07:00-18:00", "maxLength": 11, "title": "Day hours",
                          "description": "When an open roof counts as open by day, HH:MM-HH:MM",
                          "x-ttywall": {"order": 19, "group": "Problems", "advanced": True}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "description": "Time zone of the day hours",
                         "x-ttywall": {"order": 20, "group": "Problems", "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        url = str(options.get("alpaca_url") or "")
        if not url and not options.get("phd2_host"):
            return ["alpaca_url"], "give an Alpaca server URL or a PHD2 host"
        if url:
            try:
                u = urlsplit(url)
                u.port  # noqa: B018  (raises for a bad port)
                ok = u.scheme in ("http", "https") and u.hostname and "@" not in u.netloc and not u.query and not u.fragment
            except ValueError:
                ok = False
            if not ok:
                return ["alpaca_url"], "needs http(s)://host:port, without user name, query or fragment"
        if (options.get("guide_warn") is not None or options.get("guide_crit") is not None) \
                and not options.get("pixel_scale"):
            return ["pixel_scale"], "the guiding limits are in arc seconds: give the pixel scale"
        if options.get("day_hours") and not DAY_HOURS.fullmatch(str(options["day_hours"])):
            return ["day_hours"], "needs HH:MM-HH:MM"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._reset()

    def _reset(self) -> None:
        self._client = al.Alpaca()
        self._devices: list[tuple[str, int, str]] | None = None
        self._slow: dict[tuple[str, int], dict[str, Any]] = {}
        self._slow_at = -math.inf
        self._ranges: dict[tuple[int, int], tuple[float | None, float | None]] = {}
        self._pointing = Pointing()

    # ---- Alpaca ------------------------------------------------------------------------------------------------

    def _setup(self, ctx: Context) -> al.Alpaca:
        c = self._client
        c.session = ctx.http()
        c.base = str(ctx.config.get("alpaca_url") or "").rstrip("/")
        c.timeout = float(ctx.config.get("timeout") or 5)
        c.headers = {}
        user = ctx.secret("alpaca_user")
        if user:
            c.headers["Authorization"] = aiohttp.encode_basic_auth(user, ctx.secret("alpaca_password") or "")
        return c

    async def _configured(self, c: al.Alpaca) -> list[tuple[str, int, str]]:
        try:
            value = await c.value("/management/v1/configureddevices")
        except al.AlpacaError as e:
            raise ValueError(f"the Alpaca server cannot list its devices (error {e.number:#x})") from None
        if value is al.MISSING:
            raise ConnectionError(f"the Alpaca server answered HTTP {c.last_status} to the device list")
        if not isinstance(value, list):
            raise ValueError("the Alpaca device list is not a list")
        out = []
        for d in value:
            if not isinstance(d, dict):
                raise ValueError("the Alpaca device list holds something else than devices")
            kind, n = al.text(d.get("DeviceType")).lower(), d.get("DeviceNumber")
            if kind in al.DEVICE_TYPES and isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 2**32:
                out.append((kind, n, al.text(d.get("DeviceName"))))
        return sorted(out, key=lambda d: (al.DEVICE_TYPES.index(d[0]), d[1]))[:MAX_DEVICES]

    async def _switches(self, c: al.Alpaca, number: int) -> list[tuple[str, float, bool]]:
        count = al.number(await c.member("switch", number, "maxswitch"))
        out = []
        for i in range(min(al.MAX_SWITCHES, int(count or 0))):
            value = al.number(await c.member("switch", number, "getswitchvalue", Id=i))
            if value is None:
                continue
            name = al.text(await c.member("switch", number, "getswitchname", Id=i)) or f"switch {i}"
            if (number, i) not in self._ranges:
                self._ranges[(number, i)] = (al.number(await c.member("switch", number, "minswitchvalue", Id=i)),
                                             al.number(await c.member("switch", number, "maxswitchvalue", Id=i)))
            out.append((name, value, self._ranges[(number, i)] == (0.0, 1.0)))
        return out

    async def _device(self, c: al.Alpaca, kind: str, number: int, members: tuple[str, ...]) -> dict[str, Any]:
        out: dict[str, Any] = {"connected": True}
        try:
            for m in members:
                v = await c.member(kind, number, m)
                if v is not al.MISSING:
                    out[m] = v
        except al.AlpacaError:  # not connected
            return {"connected": False}
        return out

    async def _read_alpaca(self, ctx: Context) -> list[tuple[str, int, str, dict[str, Any]]]:
        c = self._setup(ctx)
        c.answered = c.refused = 0
        slow = self._now() - self._slow_at >= SLOW_S
        chosen = ctx.config.get("devices") or []
        if chosen:
            devices = [(str(d["type"]), int(d.get("number") or 0), al.text(d.get("label"))) for d in chosen]
        else:
            if slow or self._devices is None:
                self._devices = await self._configured(c)
            devices = self._devices
        out = []
        for kind, n, label in devices:
            key = (kind, n)
            if slow or key not in self._slow:
                try:
                    state = await c.member(kind, n, "connected")
                except al.AlpacaError:
                    state = False
                if state is False:
                    values: dict[str, Any] = {"connected": False}
                elif kind == "switch":
                    values = {"connected": True}
                    try:
                        values["switches"] = await self._switches(c, n)
                    except al.AlpacaError:
                        values = {"connected": False}
                else:
                    values = await self._device(c, kind, n, al.SLOW.get(kind, ()))
                self._slow[key] = values
            values = self._slow[key]
            if values["connected"] and kind in al.FAST:
                values = await self._device(c, kind, n, al.FAST[kind])
                if not values["connected"]:
                    self._slow[key] = values
            out.append((kind, n, label, values))
        if c.refused and not c.answered:
            raise ConnectionError(f"the Alpaca server answered HTTP {c.last_status}")
        if slow:
            self._slow_at = self._now()
        return out

    # ---- facts -------------------------------------------------------------------------------------------------

    def _mount(self, v: Mapping[str, Any], put: Callable[[str, Any], None]) -> None:
        parked, slewing, tracking = (al.flag(v.get(k)) for k in ("atpark", "slewing", "tracking"))
        if parked:
            put("state", "parked")
        elif slewing:
            put("state", "slewing")
        elif tracking:
            put("state", "tracking")
        elif parked is not None or tracking is not None or slewing is not None:
            put("state", "idle")
        put("tracking", tracking)
        put("at_home", al.flag(v.get("athome")))
        ra, dec = al.number(v.get("rightascension")), al.number(v.get("declination"))
        alt, az = al.number(v.get("altitude")), al.number(v.get("azimuth"))
        ra = ra if ra is not None and 0 <= ra < 24 else None
        dec = dec if dec is not None and -90 <= dec <= 90 else None
        for key, val, digits in (("ra", ra, 5), ("dec", dec, 4), ("alt", alt, 2), ("az", az, 2)):
            put(key, None if val is None else round(val, digits))
        put("pier_side", al.enum(v.get("sideofpier"), PIER))
        put("tracking_rate", al.enum(v.get("trackingrate"), RATES))
        if tracking and not slewing and not parked:
            ha = self._pointing.hour_angle(self._now(), ra, dec, alt, az)
            if ha is not None:
                put("hour_angle", round(ha, 3))
                put("meridian_in_s", round(-ha * 3600 * SIDEREAL))
        else:
            self._pointing.track.clear()

    def _alpaca_facts(self, devices: list[tuple[str, int, str, dict[str, Any]]], facts: dict[str, Any],
                      named: bool) -> list[tuple[str, str]]:
        """Fill ``facts``; returns (prefix, label) of every device, the second camera being ``camera2``. ``named``:
        the labels are the user's (fact ``label``), else the server's own device names (fact ``device``)."""
        seen: dict[str, int] = {}
        out: list[tuple[str, str]] = []
        switches: list[tuple[str, float, bool]] = []
        safe: list[bool | None] = []
        for kind, _, label, v in devices:
            if kind == "safetymonitor":
                safe.append(al.flag(v.get("issafe")))
                continue
            if kind == "switch":
                switches += v.get("switches") or []
                continue
            base = PREFIX[kind]
            seen[base] = seen.get(base, 0) + 1
            p = base if seen[base] == 1 else f"{base}{seen[base]}"
            out.append((p, label))

            def put(key: str, value: Any, p: str = p) -> None:
                if value is not None and value != "":
                    facts[f"{p}.{key}"] = value

            put("label" if named else "device", label)
            put("connected", v["connected"])
            if not v["connected"]:
                continue
            if kind == "telescope":
                if seen[base] == 1:
                    self._mount(v, put)
            elif kind == "camera":
                put("state", al.enum(v.get("camerastate"), CAMERA_STATES))
                put("ccd_temperature", al.number(v.get("ccdtemperature")))
                put("cooler_on", al.flag(v.get("cooleron")))
                put("cooler_power", al.number(v.get("coolerpower")))
                put("set_temperature", al.number(v.get("setccdtemperature")))
                put("percent", al.number(v.get("percentcompleted")))
            elif kind == "focuser":
                put("position", al.number(v.get("position")))
                put("temperature", al.number(v.get("temperature")))
                put("moving", al.flag(v.get("ismoving")))
            elif kind == "filterwheel":
                pos, names = al.number(v.get("position")), v.get("names")
                if pos is not None:
                    put("position", int(pos))
                    if pos < 0:
                        put("moving", True)
                    elif isinstance(names, list) and pos < len(names):
                        put("name", al.text(names[int(pos)]))
            elif kind == "rotator":
                put("position", al.number(v.get("position")))
            elif kind == "dome":
                put("shutter", al.enum(v.get("shutterstatus"), SHUTTER))
                put("azimuth", al.number(v.get("azimuth")))
                put("at_park", al.flag(v.get("atpark")))
                put("slewing", al.flag(v.get("slewing")))
            elif kind == "covercalibrator":
                put("state", al.enum(v.get("coverstate"), COVER))
            elif kind == "observingconditions" and seen[base] == 1:
                for m in CONDITIONS:
                    n = al.number(v.get(m))
                    put(m, None if n is None else round(n, 2))
        if safe:
            facts["safe"] = False if False in safe else None if None in safe else True
        if switches:
            facts["switches.names"] = [s[0] for s in switches]
            facts["switches.values"] = [round(s[1], 2) for s in switches]
            facts["switches.on_off"] = [int(s[2]) for s in switches]
        return out

    def _guide_facts(self, g: _phd2.Guiding, scale: float | None, facts: dict[str, Any]) -> None:
        g.prune()
        unit, k = ("arcsec", scale) if scale else ("px", 1.0)
        facts["guide.unit"] = unit
        if g.state:
            facts["guide.state"] = g.state.lower() if g.state != "LostLock" else "star lost"
        facts["guide.settling"] = g.settling_since is not None
        rms = g.rms()
        if rms:
            facts["guide.rms_ra"], facts["guide.rms_dec"], facts["guide.rms_total"] = (round(x * k, 2) for x in rms[:3])
            facts["guide.samples"] = rms[3]
        facts["guide.dithers"] = len(g.dithers)
        facts["guide.star_lost"] = len(g.losses)
        if g.lost_since is not None:
            facts["guide.lost_for_s"] = round(self._now() - g.lost_since)
        recent = list(g.samples)[-HISTORY_POINTS:]
        facts["guide.history_t"] = [round(s[0] - self._now()) for s in recent]  # seconds before now
        facts["guide.history_ra"] = [round(s[1] * k, 2) for s in recent]
        facts["guide.history_dec"] = [round(s[2] * k, 2) for s in recent]
        facts["guide.history_mark"] = [s[3] for s in recent]  # 0 guiding, 1 settling, 2 dither
        if g.alert:
            facts["guide.alert"] = g.alert

    # ---- items -------------------------------------------------------------------------------------------------

    def _is_day(self, ctx: Context) -> bool:
        m = DAY_HOURS.fullmatch(str(ctx.config.get("day_hours") or "07:00-18:00"))
        assert m  # check_config
        start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
        t = datetime.fromtimestamp(self._now(), ZoneInfo(str(ctx.config.get("timezone") or "UTC")))
        at = t.hour * 60 + t.minute
        return start <= at < end if start <= end else at >= start or at < end

    def _items(self, ctx: Context, facts: Mapping[str, Any], devices: list[tuple[str, str]],
               guiding: _phd2.Guiding | None) -> list[Item]:
        cfg, items = ctx.config, []

        def add(key: str, title: str, bad: bool, sev: str, detail: str) -> None:
            items.append(Item(key, title, Severity.parse(sev) if bad else Severity.OK, detail,
                              labels={"kind": key.split("/")[0]}))

        def on(name: str) -> str:
            v = str(cfg.get(name) or "off")
            return "" if v == "off" else v

        if on("unsafe") and "safe" in facts:
            safe = facts["safe"]
            if safe is None:
                add("safety/monitor", "safety monitor", True, "unknown", "cannot be read")
            else:
                add("safety/monitor", "safety monitor", not safe, on("unsafe"), "safe" if safe else "not safe")
        for p, _ in devices:
            if p.startswith("camera"):
                power, limit = facts.get(f"{p}.cooler_power"), cfg.get("cooler_warn")
                if limit is not None and power is not None:
                    add(f"{p}/cooler", f"{p} cooler", power >= limit, "warn", f"cooler at {power:.0f}%")
                temp, target = facts.get(f"{p}.ccd_temperature"), facts.get(f"{p}.set_temperature")
                limit = cfg.get("temp_delta_warn")
                if limit is not None and temp is not None and target is not None and facts.get(f"{p}.cooler_on"):
                    add(f"{p}/temperature", f"{p} temperature", abs(temp - target) > limit, "warn",
                        f"sensor {temp:.1f} C, set {target:.1f} C")
            elif p.startswith("dome") and on("roof_open_by_day") and facts.get(f"{p}.shutter"):
                shutter = facts[f"{p}.shutter"]
                bad = shutter in ("open", "opening") and self._is_day(ctx)
                add(f"{p}/roof", "roof" if p == "dome" else p, bad, on("roof_open_by_day"),
                    f"{shutter}" + (" by day" if bad else ""))
        if guiding is not None:
            state = facts.get("guide.state")
            total = facts.get("guide.rms_total")
            warn, crit = cfg.get("guide_warn"), cfg.get("guide_crit")
            if (warn is not None or crit is not None) and state in ("guiding", "star lost") \
                    and total is not None and facts.get("guide.samples", 0) >= 5:
                sev = "crit" if crit is not None and total >= crit else "warn" if warn is not None and total >= warn else ""
                add("guiding/rms", "guiding RMS", bool(sev), sev or "warn", f'{total:.2f}" total')
            if cfg.get("star_lost") is not None and state:
                lost = facts.get("guide.lost_for_s")
                add("guiding/star", "guide star", lost is not None and lost >= cfg["star_lost"], "warn",
                    "star lost" if lost is not None else "star held")
            if on("not_tracking_while_guiding") and state in ("guiding", "star lost") \
                    and facts.get("mount.tracking") is not None:
                bad = not facts["mount.tracking"]
                add("mount/tracking", "mount tracking", bad, on("not_tracking_while_guiding"),
                    "not tracking while guiding" if bad else "tracking")
        if cfg.get("flip_minutes") is not None and "mount.meridian_in_s" in facts:
            left = facts["mount.meridian_in_s"]
            add("mount/meridian", "meridian", 0 <= left <= cfg["flip_minutes"] * 60, "info", meridian_text(left))
        return items

    # ---- the loop ----------------------------------------------------------------------------------------------

    async def step(self, ctx: Context, phd: _phd2.Listener | None) -> Snapshot:
        url = ctx.config.get("alpaca_url")
        devices: list[tuple[str, int, str, dict[str, Any]]] = []
        error: Exception | None = None
        if url:
            try:
                devices = await self._read_alpaca(ctx)
            except (ConnectionError, ValueError) as e:
                error = e
                self._slow.clear()
                self._slow_at, self._devices = -math.inf, None
                self._pointing.track.clear()
        phd_up = phd is not None and phd.up
        if not phd_up:
            if error is not None:
                raise error
            if not url:
                raise ConnectionError(phd.error if phd else "nothing to read")
        facts: dict[str, Any] = {}
        prefixes = self._alpaca_facts(devices, facts, bool(ctx.config.get("devices")))
        if phd_up:
            assert phd is not None
            scale = al.number(ctx.config.get("pixel_scale"))
            self._guide_facts(phd.guiding, scale, facts)
        adapters = {**({"alpaca": error is None} if url else {}), **({"phd2": phd_up} if phd else {})}
        for name, up in adapters.items():
            facts[f"adapters.{name}"] = "ok" if up else "down"
        items = self._items(ctx, facts, prefixes, phd.guiding if phd_up and phd else None)
        for name, up in adapters.items():
            if not up:
                detail = str(error) if name == "alpaca" else phd.error if phd else ""
                items.append(Item(f"adapter/{name}", "Alpaca server" if name == "alpaca" else "PHD2",
                                  Severity.UNKNOWN, detail[:80], labels={"kind": "adapter"}))
        strip = [str(facts[k]) for k in ("mount.state",) if k in facts]
        if "guide.rms_total" in facts and facts.get("guide.state") == "guiding":
            strip.append(f"RMS {facts['guide.rms_total']:.2f}{'\"' if facts['guide.unit'] == 'arcsec' else ' px'}")
        if strip:
            facts["strip"] = " ".join(strip)[:40]
        return Snapshot(items=tuple(items), facts=facts)

    def _listener(self, ctx: Context) -> _phd2.Listener | None:
        host = str(ctx.config.get("phd2_host") or "").strip()
        if not host:
            return None
        guiding = _phd2.Guiding(self._now, float(ctx.config.get("rms_window") or 600))
        return _phd2.Listener(host, int(ctx.config.get("phd2_port") or 4400), guiding, ctx.logger)

    async def run(self, ctx: Context) -> None:
        self._reset()
        phd = self._listener(ctx)
        task = asyncio.create_task(phd.run()) if phd else None
        try:
            if phd:
                await asyncio.wait_for(phd.ready.wait(), 2 * _phd2.CONNECT_S + 1)
            while True:
                if task and task.done():
                    task.result()  # a listener that died must not leave old guiding data looking current
                    raise ConnectionError("the PHD2 listener stopped")
                ctx.publish(await self.step(ctx, phd))
                await asyncio.sleep(ctx.interval)
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test(self, ctx: Context) -> str:
        self._reset()
        found = []
        if ctx.config.get("alpaca_url"):
            devices = await self._read_alpaca(ctx)
            names = [f"{k} {n}" + ("" if v["connected"] else " (not connected)") for k, n, _, v in devices]
            found.append(f"Alpaca: {', '.join(names) if names else 'no devices'}")
        phd = self._listener(ctx)
        if phd:
            task = asyncio.create_task(phd.run())
            try:
                await asyncio.wait_for(phd.ready.wait(), 2 * _phd2.CONNECT_S + 1)
                if not phd.up:
                    raise ConnectionError(phd.error)
                found.append(f"PHD2: {phd.guiding.state or 'connected'}")
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        return "; ".join(found)[:200]


# ---- widgets ---------------------------------------------------------------------------------------------------

_PIXELS = {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
           "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}

# 3 x 5 letters of the mount states (the big digits of the plugin API draw digits only)
LETTERS = {"A": "010101111101101", "C": "011100100100011", "D": "110101101101110", "E": "111100110100111",
           "G": "011100101101011", "I": "111010010010111", "K": "101101110101101", "L": "100100100100111",
           "N": "101111111111101", "P": "110101110100100", "R": "110101110101101", "S": "011100010001110",
           "T": "111010010010010", "W": "101101111111101"}
STATE_FG = {"parked": C_GREY, "slewing": C_YELLOW, "tracking": C_GREEN, "idle": C_CYAN}


def big_word(canvas: Canvas, x: int, y: int, word: str, fg: int) -> bool:
    """``word`` in 3x5 letters; False when it does not fit (or has another letter)."""
    if len(word) * 4 - 1 > canvas.w - x or y + 5 > canvas.h or any(c not in LETTERS for c in word):
        return False
    block = canvas.glyphs.shades[-1]
    for i, ch in enumerate(word):
        for k, bit in enumerate(LETTERS[ch]):
            if bit == "1":
                canvas.text(x + i * 4 + k % 3, y + k // 3, block, fg)
    return True


def clock_text(seconds: float) -> str:
    m = int(abs(seconds) // 60)
    return f"{m // 60} h {m % 60:02d}"


def meridian_text(seconds: float) -> str:
    return f"meridian in {clock_text(seconds)}" if seconds >= 0 else f"past the meridian {clock_text(seconds)}"


def hours_text(hours: float) -> str:
    m = int(round(hours * 60)) % (24 * 60)
    return f"{m // 60:02d}h {m % 60:02d}m"


def degrees_text(degrees: float) -> str:
    m = int(round(abs(degrees) * 60))
    return f"{'-' if degrees < 0 and m else '+'}{m // 60:02d}° {m % 60:02d}'"


def _rows(canvas: Canvas, y: int, lines: list[tuple[str, int]]) -> None:
    for i, (s, fg) in enumerate(lines):
        if y + i < canvas.h:
            canvas.text_ellipsis(0, y + i, s, canvas.w, fg)


def no_data(f: Mapping[str, Any], text: str) -> str:
    return "Alpaca server not reachable" if f.get("adapters.alpaca") == "down" else text


class StatusWidget:
    """Mount state in big letters, target coordinates, altitude and azimuth, pier side, time to the meridian."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        state = f.get("mount.state")
        if not state:
            notice(canvas, view, "mount not connected" if f.get("mount.connected") is False else no_data(f, "no mount data"))
            return
        fg = STATE_FG.get(state, C_WHITE)
        lines: list[tuple[str, int]] = []
        if "mount.ra" in f and "mount.dec" in f:
            lines.append((f"RA {hours_text(f['mount.ra'])}  Dec {degrees_text(f['mount.dec'])}", C_WHITE))
        where = [f"alt {f['mount.alt']:.1f}"] if "mount.alt" in f else []
        where += [f"az {f['mount.az']:.1f}"] if "mount.az" in f else []
        where += [f"pier {f['mount.pier_side']}"] if "mount.pier_side" in f else []
        if where:
            lines.append(("  ".join(where), C_GREY))
        if "mount.meridian_in_s" in f:
            lines.append((meridian_text(f["mount.meridian_in_s"]), C_CYAN))
        if canvas.h >= 5 + len(lines) and big_word(canvas, 0, 0, state.upper(), fg):
            _rows(canvas, 6 if canvas.h >= 6 + len(lines) else 5, lines)
            return
        canvas.text_ellipsis(0, 0, state.upper(), canvas.w, fg, bold=True)
        _rows(canvas, 1, lines)


class GuidingWidget(PixelGuiding):
    """Total RMS in big digits, RA and Dec, a graph of the last minutes, "star lost" in words. On a graphics display
    whose client shows pixel boxes it is a picture (``plugins/_observatory_box.py``). Option: ``pixels``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {"pixels": _PIXELS}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.init_pixels(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "guide.unit" not in f:
            notice(canvas, view, "PHD2 not reachable" if f.get("adapters.phd2") == "down" else "no guiding data")
            return
        unit = '"' if f["guide.unit"] == "arcsec" else " px"
        state = str(f.get("guide.state") or "unknown")
        lost = state == "star lost"
        word = "STAR LOST" if lost else state.upper() + (", settling" if f.get("guide.settling") else "")
        head = f"{word}  dithers {f.get('guide.dithers', 0)}  lost {f.get('guide.star_lost', 0)}"
        canvas.text_ellipsis(0, 0, head, canvas.w, C_RED if lost else C_GREEN if state == "guiding" else C_GREY,
                             bold=lost)
        if canvas.h < 2:
            return
        y = 1
        if "guide.rms_total" in f:
            total = f"{f['guide.rms_total']:.2f}"
            sides = f"RA {f['guide.rms_ra']:.2f}{unit}  Dec {f['guide.rms_dec']:.2f}{unit}"
            big_h = max(0, min(7, canvas.h // 3))
            drawn = draw_big(canvas, 0, y, total, C_WHITE, canvas.w - 12, big_h) if big_h >= 3 else None
            if drawn:
                canvas.text_ellipsis(drawn[0] + 1, y + drawn[1] - 1, 'arcsec RMS' if unit == '"' else 'px RMS', canvas.w - drawn[0] - 1, C_GREY)
                y += drawn[1]
                canvas.text_ellipsis(0, y, sides, canvas.w, C_GREY)
            else:
                canvas.text_ellipsis(0, y, f"RMS {total}{unit}  {sides}", canvas.w, C_WHITE, bold=True)
            y += 1
        self._graph(canvas, y, f, unit)

    @staticmethod
    def _graph(canvas: Canvas, top: int, f: Mapping[str, Any], unit: str) -> None:
        ra, dec = list(f.get("guide.history_ra") or []), list(f.get("guide.history_dec") or [])
        h = canvas.h - top - 1  # the last line is the legend
        left = 6
        w = canvas.w - left
        if not ra or h < 2 or w < 8:
            return
        ra, dec = ra[-w:], dec[-w:]
        peak = max(0.5, *(abs(v) for v in ra + dec))
        half = canvas.glyphs.half_blocks
        steps = h * 2 if half else h

        def at(v: float) -> int:
            return max(0, min(steps - 1, int((peak - v) / (2 * peak) * (steps - 1) + 0.5)))

        for x in range(w):
            canvas.text(left + x, top + at(0.0) // (2 if half else 1), "-", C_DIM)
        for i, (a, d) in enumerate(zip(ra, dec)):
            x = left + w - len(ra) + i
            yd, ya = at(d), at(a)
            canvas.text(x, top + (yd // 2 if half else yd), "o", C_YELLOW)
            canvas.text(x, top + (ya // 2 if half else ya), ("▄" if ya % 2 else "▀") if half else "#", C_CYAN)
        canvas.text_ellipsis(0, top, f"+{peak:.1f}", left - 1, C_DIM)
        canvas.text_ellipsis(0, top + h - 1, f"-{peak:.1f}", left - 1, C_DIM)
        key = "▀▄" if half else "#"
        canvas.text_ellipsis(left, top + h, f"{key} RA   o Dec   ({'arcsec' if unit == '\"' else 'pixels'})", w, C_GREY)


class PointingWidget(PixelPointing):
    """Where the telescope points on a polar sky plot: the horizon, rings at 30 and 60 degrees, a mark with the
    target's name, the mount state and altitude and azimuth. On a graphics display it is a picture with the bright
    stars and the target's path. Options: ``east``, ``stars``, ``pixels``, ``hour_format``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "east": {"enum": ["left", "right"], "default": "left", "title": "East on the plot",
                 "description": "left: the sky as you look up; right: as a map"},
        "stars": {"type": "boolean", "default": True, "title": "Bright stars (picture)"},
        "hour_format": {"enum": ["24h", "12h"], "title": "Hours (picture)", "description": "Empty: 24h"},
        "pixels": _PIXELS}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.east_left = (options or {}).get("east") != "right"
        self.init_pixels(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        state = f.get("mount.state")
        if not state:
            notice(canvas, view, "mount not connected" if f.get("mount.connected") is False else no_data(f, "no mount data"))
            return
        alt, az = f.get("mount.alt"), f.get("mount.az")
        target = str(f.get("target.name") or "")
        where = "" if alt is None or az is None else f"alt {alt:.0f}  az {az:.0f}"
        plot = Polar(canvas, caps, east_left=self.east_left)
        if plot.radius < 6:
            _rows(canvas, 0, [(state.upper(), STATE_FG.get(state, C_WHITE)), (target, C_YELLOW), (where, C_WHITE)]
                  if target else [(state.upper(), STATE_FG.get(state, C_WHITE)), (where, C_WHITE)])
            return
        px = plot.frame()
        px.flush(canvas)
        plot.letters()
        canvas.text_ellipsis(0, 0, state.upper(), plot.cx - 2, STATE_FG.get(state, C_WHITE), bold=True)
        if alt is None or az is None:
            return
        canvas.text_ellipsis(0, canvas.h - 1, where, canvas.w, C_GREY)
        if alt < 0:
            canvas.text_ellipsis(0, 1, "below horizon", plot.cx - 2, C_GREY)
            return
        x, y = plot.at(az, alt)
        row = y // plot.vpc if plot.half else y
        canvas.text(x, row, "+", C_CYAN, bold=True)
        if target:
            lx = x + 2 if x + 2 + len(target) <= canvas.w else max(0, x - 1 - len(target))
            canvas.text_ellipsis(lx, row, target, canvas.w - lx, C_YELLOW, bold=True)


def equipment_rows(f: Mapping[str, Any]) -> list[tuple[str, str, int]]:
    rows: list[tuple[str, str, int]] = []
    if "safe" in f:
        safe = f["safe"]
        rows.append(("safety", "SAFE" if safe else "UNSAFE" if safe is False else "unknown",
                     C_GREEN if safe else C_RED if safe is False else C_GREY))
    for base in ("camera", "focuser", "filter", "rotator", "dome", "cover"):
        for p in (base, *(f"{base}{i}" for i in range(2, MAX_DEVICES + 1))):
            if f"{p}.connected" not in f:
                continue
            plain = "roof" if p == "dome" else p
            name = str(f.get(f"{p}.label") or (f.get(f"{p}.device") if p != base else "") or plain)
            if not f[f"{p}.connected"]:
                rows.append((name, "not connected", C_GREY))
                continue
            parts: list[str] = []
            if base == "camera":
                parts += [str(f[f"{p}.state"])] if f"{p}.state" in f else []
                if f"{p}.ccd_temperature" in f:
                    target = f" (set {f[f'{p}.set_temperature']:.0f})" if f"{p}.set_temperature" in f else ""
                    parts.append(f"{f[f'{p}.ccd_temperature']:.1f} C{target}")
                if f.get(f"{p}.cooler_on") is False:
                    parts.append("cooler off")
                elif f"{p}.cooler_power" in f:
                    parts.append(f"cooler {f[f'{p}.cooler_power']:.0f}%")
            elif base == "focuser":
                parts += [f"{f[f'{p}.position']:.0f}"] if f"{p}.position" in f else []
                parts += [f"{f[f'{p}.temperature']:.1f} C"] if f"{p}.temperature" in f else []
                parts += ["moving"] if f.get(f"{p}.moving") else []
            elif base == "filter":
                parts.append("moving" if f.get(f"{p}.moving") else str(f.get(f"{p}.name") or f.get(f"{p}.position", "-")))
            elif base == "rotator":
                parts += [f"{f[f'{p}.position']:.1f} deg"] if f"{p}.position" in f else []
            elif base == "dome":
                parts += [str(f[f"{p}.shutter"])] if f"{p}.shutter" in f else []
                parts += [f"az {f[f'{p}.azimuth']:.0f}"] if f"{p}.azimuth" in f else []
            else:
                parts += [str(f[f"{p}.state"])] if f"{p}.state" in f else []
            rows.append((name, ", ".join(parts) or "-", C_WHITE))
    on_off = f.get("switches.on_off") or []
    for name, value, binary in zip(f.get("switches.names") or [], f.get("switches.values") or [], on_off):
        rows.append((str(name), ("on" if value else "off") if binary else f"{value:g}", C_WHITE))
    return rows


def _table(canvas: Canvas, rows: list[tuple[str, str, int]]) -> None:
    name_w = min(max(len(r[0]) for r in rows), canvas.w // 2)
    shown = rows if len(rows) <= canvas.h else rows[: max(0, canvas.h - 1)]
    for y, (name, value, fg) in enumerate(shown):
        canvas.text_ellipsis(0, y, name, name_w, C_GREY)
        canvas.text_ellipsis(name_w + 2, y, value, max(0, canvas.w - name_w - 2), fg)
    if len(shown) < len(rows):
        canvas.text_ellipsis(0, canvas.h - 1, f"+{len(rows) - len(shown)} more", canvas.w, C_DIM)


class EquipmentWidget:
    """Safety, camera, focuser, filter, rotator, roof or dome, cover and switches, one row each."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = equipment_rows(view.facts)
        if not rows:
            notice(canvas, view, no_data(view.facts, "no equipment data"))
            return
        _table(canvas, rows)


CONDITION_TEXT = (("cloudcover", "cloud cover", "{:.0f} %"), ("temperature", "temperature", "{:.1f} C"),
                  ("dewpoint", "dew point", "{:.1f} C"), ("humidity", "humidity", "{:.0f} %"),
                  ("windspeed", "wind", "{:.1f} m/s"), ("windgust", "gust", "{:.1f} m/s"),
                  ("rainrate", "rain", "{:.1f} mm/h"), ("skytemperature", "sky temperature", "{:.1f} C"),
                  ("skyquality", "sky quality", "{:.2f} mag/arcsec2"), ("skybrightness", "sky brightness", "{:g} lux"),
                  ("starfwhm", "seeing (FWHM)", "{:.1f} arcsec"))


class ConditionsWidget:
    """The values of the observing-conditions device."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = [(label, fmt.format(view.facts[f"conditions.{key}"]), C_WHITE)
                for key, label, fmt in CONDITION_TEXT if f"conditions.{key}" in view.facts]
        if not rows:
            notice(canvas, view, no_data(view.facts, "no conditions data"))
            return
        _table(canvas, rows)


ObservatoryPlugin.widgets = {"status": StatusWidget, "pointing": PointingWidget, "guiding": GuidingWidget,
                             "equipment": EquipmentWidget,
                             "conditions": ConditionsWidget, "problems": ProblemsWidget}

StatusWidget.size_hints = SizeHints((32, 5), (48, 11), None, "both")
PointingWidget.size_hints = SizeHints((24, 11), (48, 27), None, "both")
GuidingWidget.size_hints = SizeHints((32, 8), (80, 20), None, "both")
EquipmentWidget.size_hints = SizeHints((32, 6), (56, 12), None, "both")
ConditionsWidget.size_hints = SizeHints((28, 6), (40, 13), None, "both")
