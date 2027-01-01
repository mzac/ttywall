"""launches plugin: the next rocket launches from Launch Library 2 by The Space Devs (docs/plugins/launches.md).

Read-only, ``GET`` only: ``<url>/launches/upcoming/?mode=detailed``. The service allows 15 requests an hour without a
key; ttywall sends at most 6 and counts down on its own clock in between. Text fields only: the feed's pictures and
logos carry licences of their own and are never fetched. Its text is untrusted (cleaned and cut here).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime
from typing import Any, AsyncIterator, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
from ttywall.plugins._common import PoliteError, PoliteFetch, sanitize
from ttywall.plugins._launches import ListWidget, NextWidget
from ttywall.render import launchesmodel as M

URL = "https://ll.thespacedevs.com/2.3.0"
CREDIT = "Launch data: The Space Devs, Launch Library 2"
PER_HOUR = 6
MIN_INTERVAL = 600.0
TICK = 30.0                  # how often the notice is looked at; the feed is asked every ``interval``
RETRY_AFTER = (0.0, 60.0, 600.0)     # pauses after failed requests in a row: quick retries would use up the hour's six
KEEP_WAS = 86400             # a moved time is shown with the old one this long
STATE_LIMIT = 100_000
# the ids of Launch Library 2's launch statuses
STATUS_IDS = {1: "go", 2: "tbd", 3: "success", 4: "failure", 5: "hold", 6: "inflight", 7: "partial", 8: "tbc",
              9: "deployed"}
_DURATION = re.compile(r"(-)?P(?:(\d{1,3})D)?(?:T(?:(\d{1,4})H)?(?:(\d{1,4})M)?(?:(\d{1,5})(?:\.\d+)?S)?)?")


def _clean(v: Any, limit: int) -> str:
    if not isinstance(v, str):
        return ""
    return " ".join(sanitize(v[:limit * 4]).split())[:limit].rstrip()


def _epoch(v: Any) -> float | None:
    if not isinstance(v, str) or len(v) > 40:
        return None
    try:
        d = datetime.fromisoformat(v)
        return d.timestamp() if d.tzinfo and 1900 < d.year < 2200 else None
    except ValueError:
        return None


def _seconds(v: Any) -> int | None:
    """An ISO 8601 duration of the timeline (``-PT38M``, ``P0D``, ``PT1H6M7S``) in seconds."""
    m = _DURATION.fullmatch(v) if isinstance(v, str) else None
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    return (-1 if m.group(1) else 1) * (d * 86400 + h * 3600 + mi * 60 + s)


def _obj(v: Any, *path: str) -> Any:
    for key in path:
        v = v.get(key) if isinstance(v, Mapping) else None
    return v


def _coordinate(v: Any, limit: float) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, 3) if -limit <= x <= limit else None


def _precision(v: Any) -> str:
    """The feed's ``net_precision`` (SEC, MIN, HR, MORN, AFTN, DAY, WEEK, M, Q1, ...) as one of ``M.PRECISIONS``."""
    word = str(_obj(v, "abbrev") or "").upper()
    if word in ("", "SEC", "MIN"):
        return "minute"
    if word == "HR":
        return "hour"
    if word in ("DAY", "MORN", "AFTN", "NET"):
        return "day"
    if re.fullmatch(r"Q[1-4]", word):
        return "quarter"
    if word in ("H1", "H2"):
        return "half"
    return "year" if word in ("Y", "FY", "YEAR") else "month"


def crewed(row: Mapping[str, Any]) -> bool:
    stages = _obj(row, "rocket", "spacecraft_stage")
    return isinstance(stages, list) and any(isinstance(s, Mapping) and s.get("launch_crew") for s in stages)


def parse(row: Any) -> dict[str, Any] | None:
    """One launch of the feed as the row of the facts, or None when it has no time or no rocket."""
    if not isinstance(row, Mapping):
        return None
    net = _epoch(row.get("net"))
    rocket = _clean(_obj(row, "rocket", "configuration", "name"), 60)
    mission = _clean(_obj(row, "mission", "name"), 90)
    whole = _clean(row.get("name"), 150)            # "Rocket | Mission"
    if "|" in whole:
        rocket = rocket or whole.split("|", 1)[0].strip()
        mission = mission or whole.split("|", 1)[1].strip()
    if net is None or not rocket:
        return None
    sid = _obj(row, "status", "id")
    chance = row.get("probability")
    steps = []
    for e in (row.get("timeline") or [])[:60] if isinstance(row.get("timeline"), list) else []:
        at, word = _seconds(_obj(e, "relative_time")), _clean(_obj(e, "type", "abbrev"), 24)
        if at is not None and word:
            steps.append([at, word])
    return {
        "id": _clean(row.get("id"), 60) or f"{rocket} {mission}", "rocket": rocket, "mission": mission,
        "kind": _clean(_obj(row, "mission", "type"), 40),
        "about": _clean(_obj(row, "mission", "description"), 200),
        "orbit": _clean(_obj(row, "mission", "orbit", "name"), 40),
        "provider": _clean(_obj(row, "launch_service_provider", "name"), 60),
        "provider_short": _clean(_obj(row, "launch_service_provider", "abbrev"), 20),
        "pad": _clean(_obj(row, "pad", "name"), 60), "site": _clean(_obj(row, "pad", "location", "name"), 80),
        "lat": _coordinate(_obj(row, "pad", "latitude"), 90), "lon": _coordinate(_obj(row, "pad", "longitude"), 180),
        "status": STATUS_IDS.get(sid, "unknown") if type(sid) is int else "unknown",
        "net": int(net), "precision": _precision(row.get("net_precision")),
        "window_start": _epoch(row.get("window_start")), "window_end": _epoch(row.get("window_end")),
        "probability": chance if type(chance) is int and 0 <= chance <= 100 else None,
        "was": None, "moved": None, "timeline": sorted(steps),
    }


def _matches(words: list[str], *texts: str) -> bool:
    return not words or any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", t, re.IGNORECASE)
                            for w in words for t in texts if t)


def track(rows: list[dict[str, Any]], before: list[Mapping[str, Any]], now: float) -> None:
    """Remembers the time a launch had before it moved (``was``), for a day after the move. A time that was only a
    day or a month was never a promised time: nothing is struck through then."""
    old = {b.get("id"): b for b in before if isinstance(b, Mapping)}
    for r in rows:
        b = old.get(r["id"])
        if b is None:
            continue
        exact = b.get("precision") in ("minute", "hour")
        if exact and isinstance(b.get("net"), int) and abs(b["net"] - r["net"]) >= 60:
            r["was"], r["moved"] = b["net"], int(now)
        elif isinstance(b.get("moved"), int) and now - b["moved"] < KEEP_WAS:
            r["was"], r["moved"] = b.get("was"), b["moved"]


class LaunchesPlugin(Plugin):
    api = 1
    name = "launches"
    title = "Rocket launches"
    category = "space"
    summary = "The next rocket launches with a countdown, from Launch Library 2 (The Space Devs)."
    keywords = ("space", "rocket", "launch", "countdown", "spaceflight", "nasa", "spacex", "satellite")
    page_scenes = ("launches",)
    default_interval = 900.0
    secrets = {"api_key": "Optional: a key of The Space Devs (supporters), for a higher limit of the service"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "providers": {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 60},
                          "maxItems": 20, "title": "Only these providers",
                          "description": "Name or short name as the feed writes it (whole words). Empty: all",
                          "x-ttywall": {"order": 1}},
            "sites": {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 60},
                      "maxItems": 20, "title": "Only these sites",
                      "description": "Words of the launch site or pad name. Empty: all", "x-ttywall": {"order": 2}},
            "crewed_only": {"type": "boolean", "default": False, "title": "Crewed launches only",
                            "x-ttywall": {"order": 3}},
            "count": {"type": "integer", "minimum": 1, "maximum": 10, "default": 6, "title": "Launches shown",
                      "description": "The next one and those after it", "x-ttywall": {"order": 4}},
            "notice_minutes": {"type": "integer", "minimum": 0, "maximum": 1440, "default": 0,
                               "title": "Notice before a launch",
                               "description": "An info item this long before the next launch. 0: none",
                               "x-ttywall": {"order": 5, "unit": "minutes"}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "Launch times are shown in it. Empty: the server's",
                         "x-ttywall": {"order": 6}},
            "hour_format": {"type": "string", "enum": ["24h", "12h"], "default": "24h", "title": "Hours",
                            "x-ttywall": {"order": 7}},
            "url": {"type": "string", "format": "uri", "title": "Service URL",
                    "description": "Only for the development mirror or an own cache: <url>/launches/upcoming/",
                    "x-ttywall": {"order": 8, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._fetch_polite = PoliteFetch(per_hour=PER_HOUR, max_bytes=8_000_000, entries=2)
        self._table: dict[str, Any] | None = None
        self._loaded = False
        self._published = False
        self._failures = 0
        self._failed: tuple[Exception, float] | None = None      # the last failure and until when it stands

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> Any:
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "interval-at-least-10m"
        return None

    @staticmethod
    def _options(ctx: Context) -> dict[str, Any]:
        c = ctx.config
        return {"providers": [str(w).strip() for w in c.get("providers") or [] if str(w).strip()],
                "sites": [str(w).strip() for w in c.get("sites") or [] if str(w).strip()],
                "crewed": bool(c.get("crewed_only")), "url": str(c.get("url") or URL).rstrip("/")}

    async def _fetch(self, ctx: Context, o: Mapping[str, Any]) -> list[dict[str, Any]]:
        limit = 50 if o["providers"] or o["sites"] else 20
        url = f"{o['url']}/launches/upcoming/?mode=detailed&limit={limit}"
        if o["crewed"]:
            url += "&is_crewed=true"
        headers = {"Accept": "application/json"}
        key = ctx.secret("api_key")
        if key:
            headers["Authorization"] = f"Token {key}"
        try:
            body = await self._fetch_polite.get(ctx.http(), url, headers=headers, what="Launch Library 2")
        except PoliteError as e:
            if e.status == 401 or (e.status == 403 and key):
                raise AuthError(f"Launch Library 2 answered {e.status}: check the API key") from None
            raise
        try:
            rows = json.loads(body)["results"]
            if not isinstance(rows, list):
                raise TypeError
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ValueError("Launch Library 2: the answer is not a list of launches") from None
        out = []
        now = self._now()                # the feed also lists the launches of the last day
        for row in rows[:100]:
            r = parse(row)
            if r is None or now - r["net"] > M.GONE_AFTER[r["precision"]] or (o["crewed"] and not crewed(row)):
                continue
            short = r.pop("provider_short")
            if _matches(o["providers"], r["provider"], short) and _matches(o["sites"], r["site"], r["pad"]):
                out.append(r)
        out.sort(key=lambda r: r["net"])
        return out[:14]            # the shown ones and a few for those that pass before the next fetch

    @staticmethod
    def _key(o: Mapping[str, Any]) -> str:
        return json.dumps(dict(o), sort_keys=True)

    def _saved(self, ctx: Context, o: Mapping[str, Any]) -> dict[str, Any] | None:
        t = ctx.load_state()
        ok = isinstance(t, dict) and t.get("key") == self._key(o) and isinstance(t.get("fetched"), int) \
            and isinstance(t.get("launches"), list) \
            and all(isinstance(r, dict) and "id" in r and type(r.get("net")) is int for r in t["launches"])
        return t if ok else None

    def _snapshot(self, ctx: Context, o: Mapping[str, Any]) -> Snapshot:
        table = self._table or {}
        rows = table.get("launches") or []
        words = [*o["providers"], *o["sites"], *(["crewed only"] if o["crewed"] else [])]
        now = self._now()
        items = []
        minutes = int(ctx.config.get("notice_minutes") or 0)
        for r in rows:
            left = r["net"] - now
            if minutes and r.get("precision") == "minute" and r.get("status") not in ("hold", *M.FINAL) \
                    and 0 < left <= minutes * 60:
                name = " ".join(x for x in (r.get("rocket"), r.get("mission")) if x)
                items.append(Item("next", f"Launch soon: {name}", Severity.INFO,
                                  M.clock_text(M.local_now(str(ctx.config.get("timezone") or ""), r["net"]),
                                               str(ctx.config.get("hour_format") or "24h"))))
                break
        return Snapshot(items=tuple(items), facts={
            "launches": [{k: v for k, v in r.items() if k != "moved"} for r in rows],
            "count": int(ctx.config.get("count") or 6), "fetched": table.get("fetched", 0),
            "tz": str(ctx.config.get("timezone") or ""), "hour_format": str(ctx.config.get("hour_format") or "24h"),
            "filtered": ", ".join(words), "credit": CREDIT, "credit_required": True})

    async def poll(self, ctx: Context) -> Snapshot:
        o = self._options(ctx)
        if not self._loaded:
            self._table, self._loaded = self._saved(ctx, o), True
        now = self._now()
        t = self._table
        if t is None or not 0 <= now - t["fetched"] < max(MIN_INTERVAL, ctx.interval) - 1:
            try:
                if self._failed is not None and now < self._failed[1]:
                    raise self._failed[0].with_traceback(None)
                try:
                    rows = await self._fetch(ctx, o)
                except Exception as e:
                    self._failed = e, now + RETRY_AFTER[min(self._failures, len(RETRY_AFTER) - 1)]
                    self._failures += 1
                    raise
                self._failures, self._failed = 0, None
            except Exception:
                # after a restart the widgets still get the saved list, which they show as old
                if t is not None and not self._published:
                    self._published = True
                    ctx.publish(self._snapshot(ctx, o))
                raise
            track(rows, t["launches"] if t else [], now)
            table = {"key": self._key(o), "fetched": int(now), "launches": rows}
            while len(json.dumps(table)) > STATE_LIMIT and table["launches"]:
                table["launches"] = table["launches"][:-1]
            self._table = table
            ctx.save_state(table)
        self._published = True
        return self._snapshot(ctx, o)

    async def collect(self, ctx: Context) -> AsyncIterator[Snapshot]:
        """Publishes more often than it fetches, so that the notice comes on time."""
        while True:
            yield await self.poll(ctx)
            await asyncio.sleep(min(TICK, ctx.interval))

    async def test(self, ctx: Context) -> str:
        rows = await self._fetch(ctx, self._options(ctx))
        if not rows:
            return "connected; no upcoming launch passes the filter"
        return f"connected; {len(rows)} upcoming launches, next: {rows[0]['rocket']}"


LaunchesPlugin.widgets = {"next": NextWidget, "list": ListWidget}
