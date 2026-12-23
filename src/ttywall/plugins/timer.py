"""timer plugin: countdowns, timers and stopwatches that ttywall owns (issue #105, docs/plugins/timer.md).

Nothing is fetched: the definitions are this source's ``timers`` option, what runs (end times) lives in the engine
(``ttywall.core.timers``, saved in the runtime state), and commands come from MQTT, the Timers page, the API and the
display's box actions. Home Assistant's own ``timer.*`` entities and timestamp sensors, read by the ``homeassistant``
source (read-only), show in the same widgets through the ``from`` option. Read-only towards everything it reads.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Mapping

from ttywall.core import timers as T
from ttywall.plugin_api import (Canvas, Context, Item, Plugin, Severity, Snapshot, SizeHints, SourceView,
                                TermProfile, big_number, big_size)
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, KpiTile, _tile_layout,
                                     bar, draw_tile_grid, fit_best)

ROLE_FG = {"accent": C_CYAN, "ok": C_GREEN, "info": C_CYAN, "warn": C_YELLOW, "crit": C_RED}
BIG_STYLES = ("auto", "bold", "thin", "line", "double", "solid")
RANK = {"finished": 0, "running": 1, "paused": 2, "idle": 3}

# Set by the application: the state store, to read other sources' ``timers`` fact (Home Assistant's timers).
STORE: Any = None


def set_store(store: Any) -> None:
    global STORE
    STORE = store


def _timer_schema() -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False, "required": ["id"],
        "properties": {
            "id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,40}$", "title": "Id",
                   "description": "Short name used in topics, commands and widget options"},
            "label": {"type": "string", "maxLength": 60, "title": "Label"},
            "kind": {"enum": list(T.KINDS), "default": "timer", "title": "Kind",
                     "description": "countdown: to a moment; timer: a duration you start; stopwatch: counts up"},
            "target": {"type": "string", "title": "Moment", "description":
                       "Countdown: 2026-12-24 18:00 (zone of the timer, or add an offset or Z); daily repeat: 18:00; "
                       "weekly repeat: mon 18:00"},
            "start": {"type": "string", "title": "Bar starts", "description":
                      "Countdown (no repeat): when the progress bar starts, e.g. 2026-12-24 08:00"},
            "repeat": {"enum": list(T.REPEATS), "default": "none", "title": "Repeat"},
            "days": {"type": "string", "title": "Weekdays", "description":
                     "Countdown with repeat daily: only on these days, e.g. mon,tue,wed,thu,fri (empty = every day)"},
            "duration": {"type": ["string", "number"], "title": "Duration", "description":
                         "Timer: 90, 25m, 1h30m or 1:30:00"},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone"},
            "seconds": {"type": "boolean", "default": True, "title": "Show seconds"},
            "role": {"enum": list(T.ROLES), "default": "accent", "title": "Colour"},
            "finish_item": {"enum": list(T.FINISH_ITEMS), "default": "off", "title": "When finished",
                            "description": "off, or raise an item of this severity (flashes until acknowledged)"},
            "finish_hold": {"type": "number", "minimum": 0, "default": 10, "title": "Finished item stays",
                            "description": "Minutes; 0 = until the timer is started again or cancelled"},
            "bell": {"type": "boolean", "default": False, "title": "Ring the bell when finished",
                     "description": "Rings the console bell of displays that have a bell setting (not in their quiet hours)"},
            "last_minutes": {"type": "number", "minimum": 0, "default": 0, "title": "Last minutes",
                             "description": "Raise an item during the last N minutes (0 = off)"},
            "last_severity": {"enum": list(T.LAST_ITEMS), "default": "info", "title": "Last minutes severity"},
        },
    }


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ---- the rows widgets draw ----------------------------------------------------------------------------------


def ha_live() -> bool:
    """A Home Assistant timer is counting down somewhere (the source then ticks once a second)."""
    st = STORE
    if st is None:
        return False
    for sid in st.source_ids():
        rows = st.fact(sid, "timers")
        if rows and any(isinstance(r, Mapping) and r.get("ha") and r.get("state") == "running" for r in rows):
            return True
    return False


def rows_for(view: SourceView, o: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The rows a widget shows, sorted: finished, running (soonest first), paused, idle. Own timers (unless
    ``own: false``), plus those of the sources in ``from``; ``timers`` filters by id."""
    rows: list[dict[str, Any]] = []
    if o.get("own", True):
        rows += [dict(r) for r in (view.facts.get("timers") or [])]
    for sid in o.get("from") or []:
        if STORE is not None and sid != view.source_id:
            rows += [dict(r) for r in (STORE.fact(sid, "timers") or [])]
    ids = [str(x) for x in (o.get("timers") or [])]
    if ids:
        rows = [r for r in rows if r.get("id") in ids or r.get("key") in ids]
    kinds = o.get("kinds") or []
    if kinds:
        rows = [r for r in rows if r.get("kind") in kinds]
    if not o.get("idle", True):
        rows = [r for r in rows if r.get("state") != "idle"]
    out = []
    for r in rows:
        v = T.describe(r, view.now)
        r["_v"] = v
        out.append(r)
    out.sort(key=lambda r: (RANK.get(r["_v"]["state"], 4), r.get("kind") == "stopwatch",
                            -r["_v"]["value"] if r.get("kind") == "stopwatch" else r["_v"]["value"],
                            str(r.get("label"))))
    return out


def _fg(r: Mapping[str, Any]) -> int:
    st = r["_v"]["state"]
    if st == "finished":
        return C_RED
    if st == "paused":
        return C_GREY
    if st == "idle":
        return C_DIM
    return ROLE_FG.get(str(r.get("role")), C_CYAN)


def _state_word(r: Mapping[str, Any]) -> str:
    return {"finished": "DONE", "paused": "paused", "idle": "ready"}.get(r["_v"]["state"], "")


_WIDGET_OPTIONS = {
    "timers": {"type": "array", "items": {"type": "string"}, "title": "Timers",
               "description": "Ids to show (default: all of them)"},
    "from": {"type": "array", "items": {"type": "string"}, "title": "Also from sources",
             "description": "Ids of homeassistant sources whose timers are shown too",
             "x-ttywall": {"source_types": ["homeassistant"]}},
    "own": {"type": "boolean", "default": True, "title": "Own timers"},
    "kinds": {"type": "array", "items": {"enum": list(T.KINDS)}, "title": "Kinds"},
    "idle": {"type": "boolean", "default": True, "title": "Show timers that are not running"},
}


class _Base:
    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})


class BigWidget(_Base):
    """The first timer (see ``rows_for``) in big digits: label above, a progress bar and the state below. Options:
    ``timers``, ``from``, ``own``, ``kinds``, ``idle``, ``bar`` (default true), ``style`` (digit style), ``label``
    (replaces the timer's label)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        **_WIDGET_OPTIONS,
        "bar": {"type": "boolean", "default": True, "title": "Progress bar"},
        "style": {"enum": list(BIG_STYLES), "default": "auto", "title": "Digit style"},
        "label": {"type": "string", "maxLength": 60, "title": "Label"}}}

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = rows_for(view, self.o)
        if not rows:
            canvas.text_ellipsis(0, 0, "no timers", canvas.w, C_GREY)
            return
        r = rows[0]
        v = r["_v"]
        label = str(self.o.get("label") or r.get("label") or "")
        fg = _fg(r)
        digits = v["digits"]
        # under the digits: "days 04:10:00" when the digits are a number of days, then the state word
        extra = "  ".join(x for x in (v.get("days", ""), _state_word(r)) if x)
        want_bar = bool(self.o.get("bar", True)) and v["progress"] is not None
        h = canvas.h
        top = 1 if label and h >= 5 else 0
        bottom = (1 if want_bar and h >= 7 else 0) + (1 if extra and h >= 6 else 0)
        style = str(self.o.get("style", "auto"))
        k, st = fit_best(digits, canvas.w, max(0, h - top - bottom), caps.glyphs, 32, style if style in BIG_STYLES else "auto")
        if not k:
            text = f"{label} {v['text']}".strip()
            canvas.text_ellipsis(0, 0, text, canvas.w, fg, bold=True)
            if h >= 2 and extra:
                canvas.text_ellipsis(0, 1, extra, canvas.w, C_GREY)
            if h >= 3 and want_bar:
                bar(canvas, 0, 2, canvas.w, v["progress"], fg)
            return
        bw, bh = big_size(digits, caps.glyphs, k, st)
        used = top + bh + bottom
        # a blank row between the digits and the bar when there is room: a filled bar right under the digits reads
        # as part of the last digit
        gap = 1 if want_bar and h >= 7 and h - used >= 1 else 0
        used += gap
        y0 = max(0, (h - used) // 2)
        if top:
            canvas.text_ellipsis(max(0, (canvas.w - len(label)) // 2), y0, label, canvas.w, C_WHITE, bold=True)
        big_number(canvas, max(0, (canvas.w - bw) // 2), y0 + top, digits, fg, k, style=st)
        y = y0 + top + bh + gap
        if want_bar and h >= 7:
            m = min(canvas.w, max(10, bw))
            bar(canvas, (canvas.w - m) // 2, y, m, v["progress"], fg)
            y += 1
        if extra and h >= 6:
            x0 = max(0, (canvas.w - len(extra)) // 2)
            canvas.text_ellipsis(x0, y, extra, canvas.w - x0,
                                 fg if v["state"] == "finished" else C_GREY, bold=v["state"] == "finished")


class ListWidget(_Base):
    """One row per timer: label, time left (elapsed for a stopwatch), state and a small progress bar. Options as
    ``timer.big`` plus ``max`` (rows)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        **_WIDGET_OPTIONS, "max": {"type": "integer", "minimum": 1, "maximum": 50, "title": "Most rows"}}}

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = rows_for(view, self.o)
        if not rows:
            canvas.text_ellipsis(0, 0, "no timers", canvas.w, C_GREY)
            return
        limit = int(self.o.get("max") or canvas.h)
        n = min(len(rows), limit, canvas.h)
        hidden = len(rows) - n
        if hidden and n > 1:
            n -= 1
        else:
            hidden = 0
        tw = max(len(r["_v"]["text"]) for r in rows[:n])
        for i, r in enumerate(rows[:n]):
            v = r["_v"]
            fg = _fg(r)
            word = _state_word(r)
            right = v["text"].rjust(tw)
            wlen = 7 if canvas.w >= 44 else 0
            barw = 10 if canvas.w >= 56 else 0
            lw = max(4, canvas.w - tw - 2 - (wlen + 1 if wlen else 0) - (barw + 1 if barw else 0))
            canvas.text_ellipsis(0, i, str(r.get("label", "")), lw, fg if v["state"] == "finished" else C_WHITE)
            x = lw + 1
            canvas.text(x, i, right, fg, bold=v["state"] in ("running", "finished"))
            x += tw + 1
            if wlen:
                canvas.text(x, i, word, C_GREY)
                x += wlen + 1
            if barw and v["progress"] is not None:
                bar(canvas, x, i, barw, v["progress"], fg)
        if hidden:
            canvas.text(0, n, f"+{hidden} more", C_GREY)


class TileWidget(_Base):
    """One tile per timer (label, big time, state). Options as ``timer.big`` plus ``size`` (auto | small)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        **_WIDGET_OPTIONS, "size": {"enum": ["auto", "small"], "default": "auto", "title": "Size"}}}

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = rows_for(view, self.o)
        if not rows:
            canvas.text_ellipsis(0, 0, "no timers", canvas.w, C_GREY)
            return
        tiles = []
        for r in rows:
            v = r["_v"]
            unit = _state_word(r) or v.get("days", "")
            tiles.append(KpiTile(str(r.get("label", ""))[:30], v["text"], _fg(r), number=v["digits"], unit=unit,
                                 dim=v["state"] == "idle"))
        # tiles wide enough for the longest time in the filled digits (about 7 cells a character at the smallest
        # size), as long as two columns stay possible; three blank columns between tiles, as "1:29:49" right before
        # the next tile's "20" reads as one number
        longest = max(len(t.number) for t in tiles)
        min_w = max(18, min(7 * longest + 3, canvas.w // 2))
        lay = _tile_layout(len(tiles), canvas.w, canvas.h, min_w, 16)
        if lay is None or lay[1] < 5:
            min_w = 18   # too low for big digits anyway: as many text tiles as fit
        draw_tile_grid(canvas, tiles, min_w=min_w, gap=3, size="small" if self.o.get("size") == "small" else "auto")


BigWidget.size_hints = SizeHints((20, 5), (40, 12), None, "both")
ListWidget.size_hints = SizeHints((30, 3), (50, 8), None, "both")
TileWidget.size_hints = SizeHints((20, 4), (48, 9), None, "both")


# ---- the plugin ---------------------------------------------------------------------------------------------


def build_snapshot(source: str, eng: T.TimerEngine, now: float | None = None) -> Snapshot:
    now = eng.clock() if now is None else now
    rows = eng.rows(source, now)
    live = eng.live(source) or ha_live()
    items = tuple(Item(k, title, Severity.parse(sev), detail, since=since)
                  for k, sev, title, detail, since in eng.items(source, now))
    running = [r for r in rows if r["state"] == "running" and r["kind"] != "stopwatch"]
    ends = [r["end"] for r in running if r.get("end")]
    facts = {
        "timers": rows,
        "tick": int(now) if live else 0,    # changes every second while something counts, so the page is redrawn
        "count": len(rows),
        "running": len([r for r in rows if r["state"] == "running"]),
        "finished": len([r for r in rows if r["state"] == "finished"]),
        "next_end": min(ends) if ends else None,
    }
    return Snapshot(items=items, facts=facts)


class TimerPlugin(Plugin):
    api = 1
    name = "timer"
    title = "Timers and countdowns"
    category = "time"
    summary = "Countdowns, timers and stopwatches."
    keywords = ('countdown', 'stopwatch', 'alarm')
    default_interval = 10.0
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "For countdown moments; default: the server's zone"},
            "timers": {"type": "array", "maxItems": 100, "items": _timer_schema(), "title": "Timers",
                       "description": "Countdowns, timers and stopwatches (the Timers page edits these)"},
        },
    }
    widgets = {"big": BigWidget, "list": ListWidget, "tile": TileWidget}

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        seen: set[str] = set()
        tz = str(options.get("timezone") or "UTC")
        for i, raw in enumerate(options.get("timers") or []):
            try:
                T.make_def("x", raw, tz)
            except (ValueError, TypeError, AttributeError) as e:
                return ["timers", i, str(e)], f"invalid-{e}"
            if raw["id"] in seen:
                return ["timers", i, "id"], "duplicate-id"
            seen.add(raw["id"])
        return None

    async def run(self, ctx: Context) -> None:
        eng = T.engine()
        tz = str(ctx.config.get("timezone") or eng.default_tz or "UTC")
        eng.configure(ctx.id, T.parse_defs(ctx.id, ctx.config, tz))
        wake = asyncio.Event()
        eng.add_waker(wake.set)
        try:
            while True:
                eng.tick()
                snap = build_snapshot(ctx.id, eng)
                ctx.publish(snap)
                live = bool(snap.facts["tick"])
                wake.clear()
                wait = (1.0 - (eng.clock() % 1.0) + 0.01) if live else max(1.0, ctx.interval / 2)
                try:
                    await asyncio.wait_for(wake.wait(), wait)
                except asyncio.TimeoutError:
                    pass
        finally:
            eng.remove_waker(wake.set)
            eng.forget_source(ctx.id)

    async def test(self, ctx: Context) -> str:
        n = len(T.parse_defs(ctx.id, ctx.config))
        return f"{n} timer{'s' if n != 1 else ''} defined"
