"""birds plugin: the birds a local BirdNET-Go heard today, from its MQTT messages (docs/plugins/birds.md).

Read-only: it subscribes and listens (``_mqtt.Subscriber`` cannot publish). Of a detection only the names, the
confidence and the time are read: ``Latitude``, ``Longitude``, ``BirdImage`` and everything else is dropped with the
parsed message, and no payload is ever logged or kept. What is kept are counts per species and 10 minutes, not single
detections. A place for the sunrise lines is the user's own secret and never leaves this process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import secrets as _secrets
import ssl
import time
from collections import deque
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping

from ttywall.core.astro import sun_times
from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
from ttywall.plugins._birds import ChorusWidget, LatestWidget, TodayWidget
from ttywall.plugins._common import parse_location, sanitize
from ttywall.plugins._mqtt import MqttAuthError, MqttError, Subscriber, valid_filter
from ttywall.render import birdsmodel as M

log = logging.getLogger(__name__)

TOPIC = "birdnet"
MIN_CONFIDENCE = 0.7
MAX_PAYLOAD = 16384
MAX_SPECIES = 200            # of one day; more is not a garden
MAX_YEAR = 500               # species of a year
LISTED = 40                  # species in the facts; the rest is one sum
MAX_AGE = 36 * 3600          # an older detection is not "today" nor "yesterday"
SAVE_EVERY = 60.0
PUBLISH_EVERY = 2.0
STATE_LIMIT = 60_000
SEEN_IDS = 30


def _name(v: Any) -> str:
    return " ".join(sanitize(v[:240]).split())[:60].rstrip() if isinstance(v, str) else ""


def _when(doc: Mapping[str, Any], tz: str, now: float) -> float:
    """The time of the detection: ``BeginTime`` (with its offset), else ``Date`` and ``Time`` in the source's zone,
    else now. A time ahead of the clock counts as now."""
    t: float | None = None
    for text, naive in ((doc.get("BeginTime"), False), (f"{doc.get('Date')}T{doc.get('Time')}", True)):
        if not isinstance(text, str) or len(text) > 40:
            continue
        try:
            d = datetime.fromisoformat(text)
        except ValueError:
            continue
        if d.year < 2000 or (d.tzinfo is None and not naive):
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=M.local(now, tz).tzinfo)
        t = d.timestamp()
        break
    return now if t is None else min(t, now)        # a clock that runs ahead


def parse(payload: bytes, tz: str, floor: float, now: float) -> dict[str, Any] | None:
    """One message as ``{name, sci, conf, at, id}``, or None when it is not a detection at or above the floor. The
    result is all that is ever taken from the message."""
    if len(payload) > MAX_PAYLOAD:
        return None
    try:
        doc = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict):
        return None
    sci, name = _name(doc.get("ScientificName")), _name(doc.get("CommonName"))
    name = name or sci
    if not name:
        return None
    conf = doc.get("Confidence")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not math.isfinite(conf) or not 0 <= conf <= 1:
        conf = None
    if floor > 0 and (conf is None or conf < floor):     # no confidence: cannot be said to meet a floor
        return None
    at = _when(doc, tz, now)
    if now - at > MAX_AGE:
        return None
    ident = doc.get("detectionId")
    return {"name": name, "sci": sci, "conf": None if conf is None else int(conf * 100 + 1e-6), "at": int(at),
            "id": str(ident)[:40] if isinstance(ident, (str, int)) and ident != "" else ""}


def _key(d: Mapping[str, Any]) -> str:
    return (d.get("sci") or d.get("name") or "").casefold()


class Book:
    """Today's and yesterday's counts and the species of the year. Plain data, so it can be saved as it is."""

    def __init__(self, data: Any = None) -> None:
        d = data if isinstance(data, dict) and data.get("v") == 1 else {}

        def table(name: str) -> dict:
            v = d.get(name)
            return dict(v) if isinstance(v, dict) else {}

        self.day = str(d.get("day") or "")
        self.since = str(d.get("since") or "")          # the first day ttywall listened
        # key -> [name, scientific name, count, first, last, confidence of the last, {bin: count}]
        self.today: dict[str, list] = {k: v for k, v in table("today").items()
                                       if isinstance(v, list) and len(v) == 7 and isinstance(v[6], dict)}
        self.yday = table("yday")                       # {"day", "bins": [144], "firsts": [minute]}
        self.year: dict[str, list] = table("year")      # key -> [name, "MM-DD" first heard]
        self.prev: dict[str, str] = table("prev")       # key -> "MM-DD" of the year before
        self.ids: deque[str] = deque((str(x) for x in d.get("ids") or []), maxlen=SEEN_IDS)

    def data(self) -> dict[str, Any]:
        return {"v": 1, "day": self.day, "since": self.since, "today": self.today, "yday": self.yday,
                "year": self.year, "prev": self.prev, "ids": list(self.ids)}

    def saved(self) -> dict[str, Any]:
        """``data`` within the state's size, as a larger one would not be kept at all. What goes, until it fits: the
        10-minute counts of the least heard species, last year's dates, the least heard species of today, the species
        of the year."""
        out = self.data()
        over = len(json.dumps(out)) - STATE_LIMIT
        if over <= 0:
            return out
        today = out["today"] = {k: list(v) for k, v in self.today.items()}
        year = out["year"] = dict(self.year)
        seldom = sorted(today, key=lambda k: today[k][2])
        for k in seldom:
            if over <= 0:
                return out
            over -= len(json.dumps(today[k][6])) - 2
            today[k][6] = {}
        if over > 0:
            over -= len(json.dumps(self.prev)) - 2
            out["prev"] = {}
        for table, keys in ((today, seldom), (year, list(year))):
            for k in keys:
                if over <= 0:
                    return out
                over -= len(json.dumps({k: table.pop(k)}))
        return out

    def roll(self, now: float, tz: str) -> None:
        """Starts a new day (and year) when the local date has changed."""
        today = M.local(now, tz).date()
        day = today.isoformat()
        if not self.since:
            self.since = day
        if day == self.day:
            return
        if self.day:
            try:
                before = date.fromisoformat(self.day)
            except ValueError:
                before = None
            if before == today - timedelta(days=1):
                bins = [0] * M.BINS
                firsts = []
                for v in self.today.values():
                    firsts.append(self._minute(v[3], tz))
                    for i, n in v[6].items():
                        bins[int(i) % M.BINS] += n
                self.yday = {"day": self.day, "bins": bins, "firsts": sorted(firsts)}
            else:
                self.yday = {}
            if before is not None and before.year != today.year:
                self.prev = {k: v[1] for k, v in self.year.items()} if before.year == today.year - 1 else {}
                self.year = {}
        self.day, self.today = day, {}

    @staticmethod
    def _minute(t: float, tz: str) -> int:
        d = M.local(t, tz)
        return d.hour * 60 + d.minute

    def add(self, d: Mapping[str, Any], now: float, tz: str) -> bool:
        """Counts a detection; False when it was counted before or belongs to no day that is kept."""
        self.roll(now, tz)
        ident = f"{d['id']}|{d['at']}|{_key(d)}"
        if ident in self.ids:
            return False
        when = M.local(d["at"], tz)
        day, k = when.date().isoformat(), _key(d)
        minute = when.hour * 60 + when.minute
        if day == self.day:
            v = self.today.get(k)
            if v is None:
                if len(self.today) >= MAX_SPECIES:
                    return False
                v = self.today[k] = [d["name"], d["sci"], 0, d["at"], d["at"], d["conf"], {}]
            v[2] += 1
            v[3] = min(v[3], d["at"])
            if d["at"] >= v[4]:
                v[4], v[5] = d["at"], d["conf"]
            b = str(minute // M.BIN_MIN)
            v[6][b] = v[6].get(b, 0) + 1
        elif self.yday.get("day") == day:                    # late: sent after midnight
            self.yday["bins"][minute // M.BIN_MIN] += 1
        else:
            return False
        self.ids.append(ident)
        mmdd = day[5:]
        if day[:4] == self.day[:4]:
            got = self.year.get(k)
            if got is None:
                if len(self.year) < MAX_YEAR:
                    self.year[k] = [d["name"], mmdd]
            elif mmdd < got[1]:
                got[1] = mmdd
        return True

    # ---- what the facts say
    def new_today(self, ignored: Callable[[str, str], bool]) -> list[str]:
        """Keys of today's species that were not heard before this year, the newest first. Nothing on the first day
        of listening: then everything would be new."""
        if not self.day or self.since >= self.day:
            return []
        keys = [k for k, v in self.today.items()
                if self.year.get(k, ["", ""])[1] == self.day[5:] and not ignored(v[0], v[1])]
        return sorted(keys, key=lambda k: -self.today[k][3])


class BirdsPlugin(Plugin):
    api = 1
    name = "birds"
    title = "Birds heard today (BirdNET-Go)"
    category = "home"
    summary = "The birds your own BirdNET-Go heard today, read from its MQTT messages."
    keywords = ("bird", "birds", "birdnet", "birdsong", "garden", "nature", "mqtt", "wildlife", "dawn chorus")
    page_scenes = ("birds",)
    default_interval = 60.0
    inherits_server_mqtt = True      # no host: the broker ttywall itself uses (docs/plugins/birds.md)
    secrets = {"password": "Password of the MQTT user (optional; leave empty to use the server's own MQTT password when no broker is named)",
               "location": "Where the microphone is, as 'lat,lon' in decimal degrees, only for the sunrise and sunset "
                           "lines (write-only; only the times are shown)"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "topic": {"type": "string", "minLength": 1, "maxLength": 200, "default": TOPIC, "title": "Topic",
                      "description": "The MQTT topic BirdNET-Go publishes to", "x-ttywall": {"order": 1}},
            "min_confidence": {"type": "number", "minimum": 0, "maximum": 1, "default": MIN_CONFIDENCE,
                               "title": "Confidence floor",
                               "description": "Detections below it are not counted (0.7 = 70 % sure)",
                               "x-ttywall": {"order": 2}},
            "ignore": {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 60},
                       "maxItems": 100, "title": "Species to ignore",
                       "description": "Common or scientific names, whole name, any case", "x-ttywall": {"order": 3}},
            "new_species_item": {"type": "boolean", "default": False, "title": "Note a new species",
                                 "description": "An info item for a species not heard before this year",
                                 "x-ttywall": {"order": 4}},
            "host": {"type": "string", "maxLength": 253, "title": "Broker",
                     "description": "Host name of another MQTT broker, e.g. mqtt.example.net. Empty: the broker ttywall "
                                    "uses (Settings > MQTT), with its port, TLS and login", "x-ttywall": {"order": 5}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "title": "Port",
                     "description": "Default 1883, or 8883 with TLS", "x-ttywall": {"order": 6}},
            "tls": {"type": "boolean", "title": "TLS", "description": "Connect with TLS (verified like every source: "
                    "the common options ca_file and verify apply)", "x-ttywall": {"order": 7}},
            "username": {"type": "string", "maxLength": 128, "title": "User name",
                         "description": "Only when the broker needs a login to read", "x-ttywall": {"order": 8}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "When the day starts and how times are shown. Empty: the server's",
                         "x-ttywall": {"order": 9}},
            "hour_format": {"type": "string", "enum": ["24h", "12h"], "default": "24h", "title": "Hours",
                            "x-ttywall": {"order": 10}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._book: Book | None = None
        self._dirty = False
        self._published = False
        self._sun: tuple[Any, dict[str, float | None] | None] = (None, None)

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        if not valid_filter(str(options.get("topic") or TOPIC)):
            return ["topic"], "not a valid MQTT topic"
        return None

    # -- connection

    async def _open(self, ctx: Context) -> Subscriber:
        host = str(ctx.config.get("host") or "")
        if not host:
            raise ValueError("no broker: set a host here or configure MQTT in the settings")
        tls = bool(ctx.config.get("tls"))
        sslctx = None
        if tls:
            sslctx = ssl.create_default_context(cafile=ctx.config.get("ca_file") or None)
            if ctx.config.get("verify") is False:
                sslctx.check_hostname = False
                sslctx.verify_mode = ssl.CERT_NONE
        user = ctx.value("username") or None
        sub = Subscriber(host, int(ctx.config.get("port") or (8883 if tls else 1883)),
                         client_id=f"ttywall-src-{_secrets.token_hex(4)}", username=user,
                         password=(ctx.secret("password") or None) if user else None, tls=sslctx,
                         timeout=float(ctx.config.get("timeout") or 10))
        try:
            await sub.connect()
            if await sub.subscribe([str(ctx.config.get("topic") or TOPIC)]):
                raise MqttError("the broker refused the subscription (check its access rules)")
        except MqttAuthError as e:
            await sub.close()
            raise AuthError(str(e)) from None
        except BaseException:
            await sub.close()
            raise
        return sub

    # -- data

    @staticmethod
    def _tz(ctx: Context) -> str:
        return str(ctx.config.get("timezone") or "")

    @staticmethod
    def _floor(ctx: Context) -> float:
        v = ctx.config.get("min_confidence")
        return MIN_CONFIDENCE if v is None else float(v)

    @staticmethod
    def _ignored(ctx: Context) -> Callable[[str, str], bool]:
        words = {" ".join(str(w).split()).casefold() for w in ctx.config.get("ignore") or []}
        return lambda name, sci: name.casefold() in words or sci.casefold() in words

    def handle(self, ctx: Context, payload: bytes) -> bool:
        """Takes one message; True when it changed the counts."""
        now = self._now()
        d = parse(payload, self._tz(ctx), self._floor(ctx), now)
        if d is None or self._ignored(ctx)(d["name"], d["sci"]) or self._book is None:
            return False
        changed = self._book.add(d, now, self._tz(ctx))
        self._dirty = self._dirty or changed
        return changed

    def load(self, ctx: Context) -> None:
        if self._book is None:
            self._book = Book(ctx.load_state())

    def _save(self, ctx: Context) -> None:
        if self._dirty and self._book is not None:
            ctx.save_state(self._book.saved())
            self._dirty = False

    def _sun_times(self, ctx: Context, day: str) -> dict[str, float | None] | None:
        secret = ctx.secret("location")
        if not secret:
            return None
        key = (secret, day)
        if self._sun[0] != key:
            lat, lon = parse_location(secret)       # its message never quotes the value
            s = sun_times(lat, lon, date.fromisoformat(day), self._tz(ctx) or "UTC")
            self._sun = key, {k: None if v is None else int(v) for k, v in
                              (("dawn", s.first_light), ("rise", s.sunrise), ("set", s.sunset),
                               ("dusk", s.last_light))}
        return self._sun[1]

    def snapshot(self, ctx: Context) -> Snapshot:
        self.load(ctx)
        book, tz, now = self._book, self._tz(ctx), self._now()
        assert book is not None
        day_before = book.day
        book.roll(now, tz)
        self._dirty = self._dirty or book.day != day_before
        ignored = self._ignored(ctx)
        heard = sorted((v for v in book.today.values() if not ignored(v[0], v[1])), key=lambda v: (-v[2], -v[4]))
        rows = [{"name": v[0], "sci": v[1], "count": v[2], "first": v[3], "last": v[4], "conf": v[5],
                 "bins": sorted([int(i), n] for i, n in v[6].items())} for v in heard]
        rest: dict[int, int] = {}
        for r in rows[LISTED:]:
            for i, n in r["bins"]:
                rest[i] = rest.get(i, 0) + n
        # the latest species is always listed, however seldom it was heard
        listed = rows[:LISTED]
        latest = max(rows, key=lambda r: r["last"], default=None)
        if latest is not None and latest not in listed:
            listed[-1] = latest
            for r, sign in ((rows[LISTED - 1], 1), (latest, -1)):
                for i, n in r["bins"]:
                    rest[i] = rest.get(i, 0) + sign * n
        year = int(book.day[:4])
        year_names = {k: v for k, v in book.year.items() if not ignored(v[0], k)}
        new = book.new_today(ignored)
        new_fact = None
        if new:
            v = book.today[new[0]]
            new_fact = {"name": v[0], "first": v[3], "count": v[2], "last_year": book.prev.get(new[0], "")}
        older = [v for v in year_names.values() if v[1] < book.day[5:] and v[1] > book.since[5:]
                 ] if book.since[:4] == book.day[:4] else [v for v in year_names.values() if v[1] < book.day[5:]]
        last_new = max(older, key=lambda v: v[1], default=None)
        # only a whole year of listening can be compared with
        whole = bool(book.prev) and book.since <= f"{year - 1}-01-01"
        items = []
        if ctx.config.get("new_species_item"):
            for k in new[:5]:
                v = book.today[k]
                items.append(Item(f"new/{k}", f"New this year: {v[0]}", Severity.INFO,
                                  "first heard " + M.clock(v[3], tz, str(ctx.config.get("hour_format") or "24h"))))
        detections = sum(r["count"] for r in rows)
        return Snapshot(items=tuple(items), facts={
            "birds": listed, "rest": sorted([i, n] for i, n in rest.items() if n > 0), "day": book.day, "tz": tz,
            "hour_format": str(ctx.config.get("hour_format") or "24h"),
            "min_confidence_pct": round(self._floor(ctx) * 100), "species_count": len(rows), "detections": detections,
            "sun": self._sun_times(ctx, book.day),
            "yesterday": {"bins": book.yday["bins"], "firsts": book.yday.get("firsts", [])}
            if book.yday.get("bins") else None,
            "new": new_fact, "last_new": {"name": last_new[0], "date": last_new[1]} if last_new else None,
            "year": year, "year_count": len(year_names),
            "year_since": book.since[5:] if book.since > f"{year}-01-01" else "",
            "last_year_by_now": sum(1 for d in book.prev.values() if d <= book.day[5:]) if whole else None,
            "summary": f"{len(rows)} species, {detections} detection{'' if detections == 1 else 's'} today"})

    # -- run

    async def run(self, ctx: Context) -> None:
        self.load(ctx)
        self._sun_times(ctx, M.local(self._now(), self._tz(ctx)).date().isoformat())    # a bad location fails at once
        try:
            sub = await self._open(ctx)
        except Exception:
            # after a restart the widgets still get what was heard, which they show as old
            if not self._published and self._book is not None and self._book.today:
                self._published = True
                ctx.publish(self.snapshot(ctx))
            raise
        tick = max(1.0, min(ctx.interval / 2, 30.0))
        try:
            last, saved, fresh = -1e9, time.monotonic(), True
            while True:
                due = time.monotonic() - last
                msg = await sub.next(max(0.05, (PUBLISH_EVERY if fresh else tick) - due))
                if msg is not None:
                    fresh = self.handle(ctx, msg[1]) or fresh
                now = time.monotonic()
                if (fresh and now - last >= PUBLISH_EVERY) or now - last >= tick:
                    ctx.publish(self.snapshot(ctx))
                    self._published = True
                    last, fresh = now, False
                if now - saved >= SAVE_EVERY:
                    self._save(ctx)
                    saved = now
        finally:
            self._save(ctx)
            await sub.close()

    async def test(self, ctx: Context) -> str:
        self._sun_times(ctx, M.local(self._now(), self._tz(ctx)).date().isoformat())    # a bad location is told
        sub = await self._open(ctx)
        try:
            n = 0
            end = time.monotonic() + min(float(ctx.config.get("timeout") or 10), 3.0)
            while time.monotonic() < end and n < 100:
                m = await sub.next(max(0.05, end - time.monotonic()))
                if m is not None and parse(m[1], self._tz(ctx), 0.0, self._now()) is not None:
                    n += 1
        finally:
            await sub.close()
        where = f"connected to {sub.host}:{sub.port}"
        if not n:
            return f"{where}; no detection in 3 s (BirdNET-Go only sends when it hears a bird)"
        return f"{where}; {n} detection{'' if n == 1 else 's'} in 3 s"


BirdsPlugin.widgets = {"today": TodayWidget, "latest": LatestWidget, "chorus": ChorusWidget}
