"""prayer plugin: prayer times of the day, calculated from the sun's position or read from a timetable the community
enters (docs/plugins/prayer.md). No network, nothing is ever requested.

The place is private: it is the write-only secret ``location``, used only for the calculation and never put in facts,
items, logs or error texts.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from ttywall.plugin_api import Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._prayer as P
from ttywall.plugins._common import parse_location
from ttywall.plugins._prayer_widgets import NextWidget, TodayWidget

TIME = r"^(([01]?[0-9]|2[0-3]):[0-5][0-9]|\+[0-9]{1,3})$"


class PrayerPlugin(Plugin):
    api = 1
    name = "prayer"
    title = "Prayer times"
    category = "time"
    summary = "Prayer times of the day with a countdown, calculated or from your timetable."
    keywords = ("salah", "namaz", "mosque", "masjid", "islamic", "adhan", "iqamah", "hijri", "fajr")
    page_scenes = ("prayer",)
    default_interval = 30.0
    secrets = {"location": "The place as 'lat,lon' in decimal degrees, e.g. 48.86,2.35, or a grid square (write-only, "
                           "used only for the calculation, never shown or sent anywhere). Not needed when your "
                           "timetable has every day"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["timezone"],
        "properties": {
            "method": {"type": "string", "enum": [*P.METHODS, "custom"], "default": "mwl", "title": "Method",
                       "description": "The convention for Fajr and Isha; ask your community which one it follows",
                       "x-ttywall": {"order": 1}},
            "asr": {"type": "string", "enum": list(P.ASR), "default": "standard", "title": "Asr",
                    "description": "standard (shadow = object + noon shadow) or hanafi (twice the object)",
                    "x-ttywall": {"order": 2}},
            "high_latitude": {"type": "string", "enum": list(P.HIGH_LATITUDE), "default": "angle",
                              "title": "High latitude rule",
                              "description": "Limits Fajr and Isha to a part of the night when the sun does not go "
                                             "low enough, or only very late", "x-ttywall": {"order": 3}},
            "place": {"type": "string", "maxLength": 40, "title": "Place name",
                      "description": "Shown on the page, e.g. the name of the prayer room", "x-ttywall": {"order": 4}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "Of the place: the times are shown in it",
                         "x-ttywall": {"order": 5}},
            "hour_format": {"type": "string", "enum": ["24h", "12h"], "title": "Clock",
                            "description": "Empty: 24h in the boxes, the server's setting on the page",
                            "x-ttywall": {"order": 6}},
            "congregation": {"type": "array", "maxItems": 6, "title": "Congregation",
                             "description": "A fixed time (13:00) or minutes after the start (+10); jumuah is the "
                                            "Friday prayer", "x-ttywall": {"order": 7},
                             "items": {"type": "object", "additionalProperties": False, "required": ["prayer", "time"],
                                       "properties": {
                                           "prayer": {"type": "string", "enum": [*P.PRAYERS, "jumuah"],
                                                      "title": "Prayer"},
                                           "time": {"type": "string", "pattern": TIME, "title": "Time or +minutes"}}}},
            "adjust": {"type": "array", "maxItems": 6, "title": "Adjust",
                       "description": "Minutes added to a calculated time", "x-ttywall": {"order": 8},
                       "items": {"type": "object", "additionalProperties": False, "required": ["prayer", "minutes"],
                                 "properties": {
                                     "prayer": {"type": "string", "enum": list(P.KEYS), "title": "Time"},
                                     "minutes": {"type": "integer", "minimum": -60, "maximum": 60,
                                                 "title": "Minutes"}}}},
            "timetable": {"type": "array", "maxItems": P.MAX_ROWS, "items": {"type": "string", "maxLength": 200},
                          "title": "Timetable",
                          "description": "CSV lines, which win over the calculation: "
                                         "date,fajr,sunrise,dhuhr,asr,maghrib,isha (YYYY-MM-DD, HH:MM)",
                          "x-ttywall": {"order": 9}},
            "hijri_offset": {"type": "integer", "minimum": -2, "maximum": 2, "default": 0, "title": "Hijri date, days",
                             "description": "Added to the calculated Hijri date to follow a local sighting",
                             "x-ttywall": {"order": 10, "unit": "days"}},
            "notify_before": {"type": "integer", "minimum": 0, "maximum": 120, "default": 0,
                              "title": "Announce before",
                              "description": "An info item this many minutes before a prayer. 0: none",
                              "x-ttywall": {"order": 11, "unit": "min"}},
            "fajr_angle": {"type": "number", "minimum": 8, "maximum": 24, "title": "Fajr angle",
                           "description": "Method custom: degrees of the sun below the horizon",
                           "x-ttywall": {"order": 12, "advanced": True}},
            "isha_angle": {"type": "number", "minimum": 8, "maximum": 24, "title": "Isha angle",
                           "description": "Method custom: degrees below the horizon",
                           "x-ttywall": {"order": 13, "advanced": True}},
            "isha_minutes": {"type": "integer", "minimum": 30, "maximum": 180, "title": "Isha after Maghrib",
                             "description": "Method custom: minutes, instead of an Isha angle",
                             "x-ttywall": {"order": 14, "advanced": True, "unit": "min"}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    @classmethod
    def check_config(cls, opts: Mapping[str, Any]) -> Any:
        custom = opts.get("method") == "custom"
        if custom and opts.get("fajr_angle") is None:
            return ("fajr_angle",), "method custom needs a Fajr angle"
        if custom and (opts.get("isha_angle") is None) == (opts.get("isha_minutes") is None):
            return ("isha_angle",), "method custom needs an Isha angle or Isha minutes, one of the two"
        for key in ("fajr_angle", "isha_angle", "isha_minutes"):
            if not custom and opts.get(key) is not None:
                return (key,), "only with method custom"
        for key in ("adjust", "congregation"):
            seen = [r.get("prayer") for r in opts.get(key) or []]
            if len(seen) != len(set(seen)):
                return (key,), "one row per prayer"
        try:
            P.parse_timetable(opts.get("timetable") or [])
        except P.TimetableError as e:
            return ("timetable", e.row), e.rule
        return None

    @staticmethod
    def _method(cfg: Mapping[str, Any]) -> P.Method:
        name = str(cfg.get("method") or "mwl")
        if name != "custom":
            return P.METHODS[name]
        return P.Method("Custom", float(cfg["fajr_angle"]), float(cfg.get("isha_angle") or 0.0),
                        int(cfg.get("isha_minutes") or 0))

    def _snapshot(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        method = self._method(cfg)
        rules = P.Rules(method, P.ASR[str(cfg.get("asr") or "standard")], str(cfg.get("high_latitude") or "angle"),
                        {r["prayer"]: int(r["minutes"]) for r in cfg.get("adjust") or []},
                        int(cfg.get("hijri_offset") or 0))
        secret = ctx.secret("location")
        position = parse_location(secret) if secret else None
        table = P.parse_timetable(cfg.get("timetable") or [])
        if position is None and not table:
            raise ValueError("set the location secret, or enter a timetable")
        now = self._now()
        tz = ZoneInfo(str(cfg.get("timezone") or "UTC"))
        today = datetime.fromtimestamp(now, tz).date()
        joins = {r["prayer"]: str(r["time"]) for r in cfg.get("congregation") or []}
        days = [P.day_of(rules, position, table, today + timedelta(days=n), tz, joins) for n in (-1, 0, 1)]     # last night's Isha can be after midnight
        angles = f"Fajr {method.fajr:g}°, Isha " + (f"{method.isha:g}°" if method.isha else
                                                   f"{method.isha_minutes} min after Maghrib" + (
                                                       f" ({method.ramadan_minutes} in Ramadan)"
                                                       if method.ramadan_minutes else ""))
        coming = next(((k, d["times"][k]) for d in days for k in P.KEYS
                       if k != "sunrise" and d["times"][k] is not None and d["times"][k] > now), None)
        facts: dict[str, Any] = {
            "prayer_days": days, "tz": tz.key, "place": str(cfg.get("place") or ""),
            "time_format": str(cfg.get("hour_format") or ""), "method_title": method.title, "angles": angles,
            "asr": str(cfg.get("asr") or "standard"), "high_latitude": P.HIGH_LATITUDE[rules.high_latitude],
            "calculated": position is not None, "has_timetable": bool(table)}
        items: tuple[Item, ...] = ()
        if coming:
            key, at = coming
            when = datetime.fromtimestamp(at, tz).strftime("%H:%M")
            facts["next_prayer"], facts["next_time"] = key.capitalize(), when
            before = 60 * int(cfg.get("notify_before") or 0)
            if before and at - now <= before:
                items = (Item(f"{ctx.id}/prayer/next", f"{key.capitalize()} at {when}", Severity.INFO),)
        return Snapshot(items=items, facts=facts)

    async def poll(self, ctx: Context) -> Snapshot:
        return self._snapshot(ctx)

    async def test(self, ctx: Context) -> str:
        snap = self._snapshot(ctx)
        today = snap.facts["prayer_days"][1]
        have = sum(today["times"][k] is not None for k in P.KEYS)
        listed = f", {len(today['from_table'])} from the timetable" if snap.facts["has_timetable"] else ""
        return f"today: {have} of {len(P.KEYS)} times{listed} ({snap.facts['method_title']})"


PrayerPlugin.widgets = {"today": TodayWidget, "next": NextWidget}
