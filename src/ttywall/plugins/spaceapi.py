"""spaceapi plugin (#823): whether a makerspace is open, from its own SpaceAPI document
(docs/plugins/spaceapi.md).

Read-only: one ``GET``. Of the document only the space's name, ``state.open``, ``state.lastchange``, ``state.message``,
the time zone, the chosen sensor readings and (when asked for) recent events are read. ``state.trigger_person``, the
names of people present, contacts, the position and everything else are never read; check-in and check-out events,
whose subject is a person, are dropped."""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
from datetime import datetime
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, bar, notice, read_capped, zone
from ttywall.plugins._ical import clean
from ttywall.plugins.calendar_ics import USER_AGENT
from ttywall.render.makerspacemodel import state_of, since_text

MAX_BYTES = 1_000_000
MAX_EVENTS = 10
MAX_READINGS = 6
PERSONAL = re.compile(r"check.?[-_ ]?(in|out)|enter|leav|left|arriv|depart|log.?(in|out)|join|sign.?(in|out)|visit",
                      re.IGNORECASE)
SENSORS = {"temperature": "Temperature", "humidity": "Humidity", "barometer": "Pressure",
           "people_now_present": "People present", "carbondioxide": "CO2", "power_consumption": "Power"}


def _epoch(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 < v < 2**33:
        return None
    return float(v)


def readings(doc: Mapping[str, Any], wanted: list[str]) -> list[dict[str, str]]:
    """The chosen sensors as ``{label, value, unit}``. Only numbers, units and the place: never a name list."""
    sensors = doc.get("sensors")
    if not isinstance(sensors, Mapping):
        return []
    out: list[dict[str, str]] = []
    for kind in wanted:
        rows = sensors.get(kind)
        for r in rows if isinstance(rows, list) else []:
            if len(out) >= MAX_READINGS or not isinstance(r, Mapping):
                continue
            v = r.get("value")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                continue
            label = SENSORS.get(kind, kind)
            place = clean(r.get("location") or "", 24)
            unit = "" if kind == "people_now_present" else clean(r.get("unit") or "", 8)
            out.append({"label": f"{label} {place}".strip(), "value": f"{v:.6g}", "unit": unit})
    return out


def events(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Recent events, newest first, without those about a person coming or going."""
    rows = doc.get("events")
    out = []
    for r in rows[:200] if isinstance(rows, list) else []:
        if not isinstance(r, Mapping):
            continue
        name, kind = clean(r.get("name") or "", 60), clean(r.get("type") or "", 40)
        t = _epoch(r.get("timestamp"))
        if name and t is not None and not PERSONAL.search(kind):
            out.append({"name": name, "type": kind, "t": int(t)})
    return sorted(out, key=lambda e: -e["t"])[:MAX_EVENTS]


class SpaceApiPlugin(Plugin):
    api = 1
    name = "spaceapi"
    title = "SpaceAPI (makerspace open or closed)"
    category = "home"
    summary = "Whether a hackerspace or workshop is open, from its own SpaceAPI endpoint."
    keywords = ("hackerspace", "makerspace", "fablab", "repair cafe", "workshop", "open sign", "club")
    page_scenes = ("makerspace",)
    default_interval = 60.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "maxLength": 512, "title": "SpaceAPI address",
                    "description": "The space's own endpoint, such as https://example.com/spaceapi.json (schema "
                                   "versions 13 to 15). Do not put a key or password in it",
                    "x-ttywall": {"order": 1}},
            "sensors": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": MAX_READINGS,
                        "title": "Sensors to show",
                        "description": "Kinds of readings the space publishes, such as temperature, humidity or "
                                       "people_now_present (a count only: names are never read)",
                        "x-ttywall": {"order": 2}},
            "events": {"type": "boolean", "default": False, "title": "Show the space's events",
                       "description": "SpaceAPI events are about things that happened and their subject can be a "
                                      "person: turn this on only if yours are fit for the wall. Check-ins and "
                                      "check-outs are always dropped", "x-ttywall": {"order": 3}},
            "open_info": {"type": "boolean", "default": False, "title": "Info when open",
                          "description": "The space becomes info while it is open, so that a rotation can hold a page",
                          "x-ttywall": {"order": 4, "advanced": True}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "Empty: the one the document names, else UTC", "x-ttywall": {"order": 5}},
            "time_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Time format",
                            "description": "inherit: 24 h in the text boxes; the page follows the server setting",
                            "x-ttywall": {"order": 6, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    @staticmethod
    def check_config(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        url = str(options.get("url") or "").strip()
        if url and not url.lower().startswith(("http://", "https://")):
            return ["url"], "an http or https address"
        return None

    async def poll(self, ctx: Context) -> Snapshot:
        url = str(ctx.config.get("url") or "").strip()
        try:    # the messages never carry the address: somebody may have put a key in it
            async with ctx.http().get(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"the SpaceAPI endpoint refused the request (HTTP {r.status})")
                if r.status != 200:
                    raise ConnectionError(f"the SpaceAPI endpoint answered HTTP {r.status}")
                data = await read_capped(r, MAX_BYTES, "the SpaceAPI document")
        except (AuthError, ConnectionError, asyncio.CancelledError):
            raise
        except asyncio.TimeoutError:
            raise TimeoutError("the SpaceAPI endpoint did not answer in time") from None
        except (aiohttp.ClientError, OSError) as e:
            raise ConnectionError(f"the SpaceAPI endpoint could not be reached ({type(e).__name__})") from None
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            raise ValueError("the SpaceAPI document is not JSON") from None
        if not isinstance(doc, Mapping) or not (doc.get("space") or isinstance(doc.get("state"), Mapping)):
            raise ValueError("not a SpaceAPI document (no space and no state)")
        return self.snapshot(ctx, doc)

    def snapshot(self, ctx: Context, doc: Mapping[str, Any]) -> Snapshot:
        cfg = ctx.config
        state = doc.get("state") if isinstance(doc.get("state"), Mapping) else {}
        opened = state.get("open") if isinstance(state.get("open"), bool) else None
        where = doc.get("location") if isinstance(doc.get("location"), Mapping) else {}
        tz = zone(str(cfg.get("timezone") or where.get("timezone") or "UTC")).key
        name = clean(doc.get("space") or "", 40) or "Makerspace"
        message = clean(state.get("message") or "", 90)
        since = _epoch(state.get("lastchange"))
        facts: dict[str, Any] = {
            "space": name, "open": opened, "since": None if since is None else int(since), "message": message,
            "readings": readings(doc, [str(s) for s in cfg.get("sensors") or []]),
            "events": events(doc) if cfg.get("events") else [], "events_on": bool(cfg.get("events")),
            "read": int(self._now()), "tz": tz}
        if cfg.get("time_format") in ("24h", "12h"):
            facts["time_format"] = cfg["time_format"]
        word = {True: "open", False: "closed", None: "unknown"}[opened]
        facts["strip"] = f"{name} {word}"
        item = Item("space", name, Severity.INFO if opened and cfg.get("open_info") else Severity.OK, word,
                    labels={"kind": "space", "state": word, "value": word})
        return Snapshot(items=(item,), facts=facts)

    async def test(self, ctx: Context) -> str:
        f = (await self.poll(ctx)).facts
        word = {True: "open", False: "closed", None: "open state unknown"}[f["open"]]
        return f"connected; {f['space']}: {word}"


# ---- widgets -------------------------------------------------------------------------------------------------------

_LETTERS = {  # 5 x 5 block letters for OPEN, CLOSED and UNKNOWN
    "C": ("01111", "10000", "10000", "10000", "01111"), "D": ("11110", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "11110", "10000", "11111"), "K": ("10010", "10100", "11000", "10100", "10010"),
    "L": ("10000", "10000", "10000", "10000", "11111"), "N": ("10001", "11001", "10101", "10011", "10001"),
    "O": ("01110", "10001", "10001", "10001", "01110"), "P": ("11110", "10001", "11110", "10000", "10000"),
    "S": ("01111", "10000", "01110", "00001", "11110"), "U": ("10001", "10001", "10001", "10001", "01110"),
    "W": ("10001", "10001", "10101", "11011", "10001"),
}
_STATE_FG = {"open": 2, "closed": C_GREY, "unknown": C_DIM}


def block_word(canvas: Canvas, word: str, y: int, colour: int) -> int:
    """``word`` in block letters, centred, as large as the box allows; the rows used, 0 when it does not fit."""
    cols = len(word) * 6 - 1
    sx = min(canvas.w // cols, 6)
    if sx < 1 or canvas.h - y < 5:
        return 0
    sy = max(1, min((sx + 1) // 2, (canvas.h - y - 3) // 5))
    x0 = (canvas.w - cols * sx) // 2
    for i, ch in enumerate(word):
        for row, bits in enumerate(_LETTERS[ch]):
            for col, bit in enumerate(bits):
                if bit == "1":
                    for k in range(sy):
                        bar(canvas, x0 + (i * 6 + col) * sx, y + row * sy + k, sx, 1.0, colour)
    return 5 * sy


def _centre(canvas: Canvas, y: int, text: str, colour: int, bold: bool = False) -> None:
    if text and 0 <= y < canvas.h:
        canvas.text_ellipsis(max(0, (canvas.w - len(text)) // 2), y, text, canvas.w, colour, bold=bold)


class _Widget:
    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass


class StateWidget(_Widget):
    """OPEN, CLOSED or UNKNOWN, since when, and the space's message."""

    size_hints = SizeHints((40, 8), (60, 16), None, "both")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "open" not in f:
            notice(canvas, view, "waiting for data")
            return
        fresh = view.status.state.value == "fresh"
        word = state_of(view)
        since = since_text(view, str(f.get("time_format") or "24h"))
        top = 1 if canvas.h > 8 else 0      # in the smallest box the message needs the row
        used = block_word(canvas, word.upper(), top, _STATE_FG[word])
        if not used:
            _centre(canvas, 0, word.upper(), _STATE_FG[word], True)
        y = top + used + 1 if used else 1
        _centre(canvas, y, since, C_WHITE, True)
        y += 1
        if fresh:
            _centre(canvas, y, str(f.get("message") or ""), C_WHITE)
            y += 1
            line = "  ·  ".join(f"{r['label']} {r['value']} {r['unit']}".strip() for r in f.get("readings") or [])
            _centre(canvas, y, line, C_GREY)


class EventsWidget(_Widget):
    """The space's recent events, newest first."""

    size_hints = SizeHints((40, 8), (60, 12), None, "both")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "events" not in f:
            notice(canvas, view, "waiting for data")
            return
        canvas.text_ellipsis(0, 0, "Recent at " + str(f.get("space") or ""), canvas.w, C_GREY, bold=True)
        rows = f.get("events") or []
        if not rows:
            canvas.text_ellipsis(0, 1, "no events" if f.get("events_on") else
                                 "events are off (source option)", canvas.w, C_GREY)
            return
        tz = zone(str(f.get("tz") or "UTC"))
        clock = "%I:%M %p" if f.get("time_format") == "12h" else "%H:%M"
        for y, e in enumerate(rows[:max(0, canvas.h - 1)], 1):
            d = datetime.fromtimestamp(e["t"], tz)
            when = f"{d:%a} {d.day:>2} {d.strftime(clock)}"
            canvas.text(0, y, when[:canvas.w], C_GREY)
            text = f"{e['name']}  {e['type']}".strip()
            canvas.text_ellipsis(len(when) + 2, y, text, canvas.w - len(when) - 2, C_WHITE)


SpaceApiPlugin.widgets = {"state": StateWidget, "events": EventsWidget}
