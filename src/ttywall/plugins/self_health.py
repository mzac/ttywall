"""self plugin: ttywall's own health (docs/plugins/self.md).

The collector table (every configured source: state, last success, duration of the last poll, last error, interval), the
number of attached viewers and the MQTT connection. It reads what the server already holds; nothing is fetched and
nothing is written. Errors are shown as the store holds them (the scheduler redacts secrets); URL credentials are cut
again here, and long errors are shortened.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice)

# Set by the application: returns ``{"sources": [{id, type, state, last_ok, last_error, interval, duration}],
# "viewers": int, "mqtt": {configured, connected, last_error}, "started": epoch, "version": str}``.
PROVIDER: Callable[[], dict[str, Any]] | None = None


def set_provider(fn: Callable[[], dict[str, Any]] | None) -> None:
    global PROVIDER
    PROVIDER = fn


_URL_AUTH = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]*@")
_QUERY = re.compile(r"(?i)([?&](?:token|key|apikey|api_key|password|secret|access_token)=)[^&\s]*")
MAX_ERROR = 200


def clean_error(text: Any) -> str:
    """One line, URL credentials and secret-looking query values removed, at most 200 characters."""
    t = " ".join(str(text or "").split())
    t = _QUERY.sub(r"\1***", _URL_AUTH.sub(r"\1***@", t))
    return t if len(t) <= MAX_ERROR else t[:MAX_ERROR - 1] + "…"


_STATE_SEV = {"fresh": Severity.OK, "stale": Severity.WARN, "failed": Severity.CRIT, "auth_failed": Severity.CRIT}
_STATE_WORD = {"fresh": "ok", "stale": "stale", "failed": "failed", "auth_failed": "auth"}


class SelfPlugin(Plugin):
    api = 1
    name = "self"
    title = "ttywall health"
    category = "builtin"
    summary = "ttywall's own health: every source's state, viewers, MQTT."
    keywords = ("collectors", "status", "sources", "health", "monitoring")
    default_interval = 10.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "slow_after": {"type": "number", "minimum": 0, "default": 0, "title": "Slow poll",
                           "description": "Warning on a source whose last poll took longer than this many seconds "
                                          "(0 = off)", "x-ttywall": {"unit": "s", "advanced": True}},
            "mqtt_alert": {"type": "boolean", "default": True, "title": "MQTT warning",
                           "description": "Raise a warning while MQTT is configured but not connected (off: the item "
                                          "stays ok and shows the state; the built-in instance has it off)",
                           "x-ttywall": {"advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def poll(self, ctx: Context) -> Snapshot:
        data = PROVIDER() if PROVIDER else {}
        return build_snapshot(data, ctx.config, self._now(), ctx.id)


def build_snapshot(data: Mapping[str, Any], cfg: Mapping[str, Any], now: float, own_id: str = "") -> Snapshot:
    slow = float(cfg.get("slow_after") or 0)
    rows = [r for r in data.get("sources") or ()]
    items: list[Item] = []
    table: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r.get("id"))
        state = str(r.get("state") or "stale")
        entry = {"id": sid, "type": str(r.get("type") or ""), "state": state, "interval": r.get("interval"),
                 "duration": r.get("duration"), "age": None if r.get("last_ok") is None else max(0.0, now - float(r["last_ok"])),
                 "error": clean_error(r["last_error"]) if r.get("last_error") else ""}
        table.append(entry)
        if sid == own_id:
            continue
        # A stale or failed source already makes an ``unknown`` problem of its own: these items are ok (data), except a
        # slow poll, so that one fault is not announced twice.
        sev, detail = Severity.OK, _STATE_WORD.get(state, state)
        d = entry["duration"]
        if state == "fresh" and slow > 0 and isinstance(d, (int, float)) and d > slow:
            sev, detail = Severity.WARN, f"slow: last poll took {d:.1f}s"
        elif state != "fresh" and entry["error"]:
            detail = f"{detail}: {entry['error']}"
        items.append(Item(sid, sid, sev, detail, labels={"kind": "source"}))
    viewers = int(data.get("viewers") or 0)
    items.append(Item("viewers", "Viewers", Severity.OK, f"{viewers} attached", labels={"kind": "viewers"}))
    mq = data.get("mqtt") or {}
    configured, connected = bool(mq.get("configured")), bool(mq.get("connected"))
    if configured:
        items.append(Item("mqtt", "MQTT", Severity.OK if connected or not cfg.get("mqtt_alert", True) else Severity.WARN,
                          "connected" if connected else "not connected" + (f": {clean_error(mq['last_error'])}" if mq.get("last_error") else ""),
                          labels={"kind": "mqtt"}))
    others = [e for e in table if e["id"] != own_id]
    facts: dict[str, Any] = {
        "kind": "self", "sources": table, "count": len(others),
        "fresh": sum(e["state"] == "fresh" for e in others),
        "stale": sum(e["state"] == "stale" for e in others),
        "failed": sum(e["state"] in ("failed", "auth_failed") for e in others),
        "viewers": viewers, "mqtt": "off" if not configured else "up" if connected else "down",
    }
    if data.get("started") is not None:
        facts["uptime"] = max(0.0, now - float(data["started"]))
    if data.get("version"):
        facts["version"] = str(data["version"])
    return Snapshot(items=items, facts=facts)


COLUMNS = (
    Column("SOURCE", 6, 10, max_width=24),
    Column("STATE", 5, 9),
    Column("LAST OK", 7, 7, "r"),
    Column("TOOK", 5, 3, "r"),
    Column("EVERY", 5, 2, "r"),
    Column("TYPE", 4, 1, max_width=14),
    Column("LAST ERROR", 10, 6, max_width=MAX_ERROR),
)


def _took(d: Any) -> str:
    if not isinstance(d, (int, float)):
        return "-"
    return f"{d * 1000:.0f}ms" if d < 1 else f"{d:.1f}s"


class CollectorsWidget:
    """One row per source: state, time since the last success, duration of the last poll, interval, type, last error
    (redacted). Failed sources come first. Narrow boxes drop type, interval and duration first, so a 40-column box still shows the error."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        shown = view.facts.get("sources") or ()
        if not shown:
            notice(canvas, view, "no sources" if view.items or view.facts else "no data")
            return
        order = {"failed": 0, "auth_failed": 0, "stale": 1, "fresh": 2}
        rows = []
        for e in sorted(shown, key=lambda e: (order.get(e["state"], 1), e["id"])):
            st = e["state"]
            fg = C_GREEN if st == "fresh" else C_YELLOW if st == "stale" else C_RED
            iv = e.get("interval")
            rows.append((Cell(e["id"], C_WHITE if st == "fresh" else fg, st != "fresh"),
                         Cell(_STATE_WORD.get(st, st), fg, st != "fresh"),
                         Cell(fmt_age(e.get("age")), C_GREY), Cell(_took(e.get("duration")), C_GREY),
                         Cell(fmt_age(iv) if isinstance(iv, (int, float)) else "-", C_DIM),
                         Cell(e.get("type") or "-", C_DIM), Cell(e.get("error") or "", C_RED)))
        draw_table(canvas, COLUMNS, rows)


class SummaryWidget:
    """A KPI block: sources fresh/stale/failed, viewers, MQTT, uptime."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "count" not in f:
            notice(canvas, view, "no data")
            return
        bad = f["failed"] + f["stale"]
        mq = f.get("mqtt", "off")
        lines = [("sources", f"{f['fresh']}/{f['count']} fresh", C_GREEN if not bad else C_RED if f["failed"] else C_YELLOW),
                 ("failed", str(f["failed"]), C_RED if f["failed"] else C_GREY),
                 ("stale", str(f["stale"]), C_YELLOW if f["stale"] else C_GREY),
                 ("viewers", str(f["viewers"]), C_WHITE),
                 ("mqtt", {"up": "connected", "down": "NOT connected", "off": "off"}.get(mq, mq),
                  C_GREEN if mq == "up" else C_RED if mq == "down" else C_DIM)]
        if f.get("uptime") is not None:
            lines.append(("uptime", fmt_age(f["uptime"]), C_GREY))
        if f.get("version"):
            lines.append(("version", str(f["version"]), C_DIM))
        w = max(len(k) for k, _, _ in lines) + 1
        for y, (k, v, fg) in enumerate(lines[:canvas.h]):
            canvas.text(0, y, k.ljust(w), C_GREY)
            canvas.text_ellipsis(w + 1, y, v, max(0, canvas.w - w - 1), fg)


SelfPlugin.widgets = {"collectors": CollectorsWidget, "summary": SummaryWidget, "problems": ProblemsWidget}

CollectorsWidget.size_hints = SizeHints((40, 6), (100, 14), None, "both")
SummaryWidget.size_hints = SizeHints((24, 5), (40, 8), None, "both")
