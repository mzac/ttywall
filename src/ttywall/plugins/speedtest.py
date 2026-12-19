"""speedtest plugin: Speedtest Tracker results (docs/plugins/speedtest.md).

Read-only: only ``GET /api/v1/results`` (and ``/api/v1/results/latest`` for Test) of Speedtest Tracker 1.x with an
API token that has the ``results:read`` ability. ttywall never starts a speed test.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (V_SPARK, C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, ProblemsWidget, Tile,
                                     draw_tiles, fmt_age, notice, spark)

SEVERITY_DEFAULTS = {"slow": "warn", "failed": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
HISTORY = 20  # results asked for (the sparklines)


def _mbps(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("number expected")
    return float(v) / 1e6


def _when(v: Any) -> float:
    if not isinstance(v, str):
        raise ValueError("timestamp expected")
    d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


class SpeedtestPlugin(Plugin):
    api = 1
    name = "speedtest"
    title = "Speedtest Tracker"
    category = "network"
    summary = "Download, upload and latency from Speedtest Tracker."
    keywords = ('internet', 'bandwidth', 'isp')
    default_interval = 600.0
    secrets = {"token": "API token of Speedtest Tracker (Settings > API tokens) with only the 'results:read' ability"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Speedtest Tracker URL",
                    "description": "Base URL, e.g. https://speedtest.example.com (the plugin adds /api/v1)",
                    "x-ttywall": {"order": 1}},
            "subscribed_download": {"type": "number", "minimum": 0, "title": "Subscribed download",
                                    "description": "Speed you pay for, in Mbit/s. Empty: download is not judged",
                                    "x-ttywall": {"order": 2, "unit": "Mbit/s"}},
            "subscribed_upload": {"type": "number", "minimum": 0, "title": "Subscribed upload",
                                  "description": "Speed you pay for, in Mbit/s. Empty: upload is not judged",
                                  "x-ttywall": {"order": 3, "unit": "Mbit/s"}},
            "min_share": {"type": "number", "minimum": 1, "maximum": 100, "default": 70, "title": "Slow below",
                          "description": "A run is slow when it is below this share of the subscribed speed",
                          "x-ttywall": {"order": 4, "unit": "%"}},
            "runs": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3, "title": "Slow runs in a row",
                     "description": "It is a problem when this many of the latest completed runs are all slow",
                     "x-ttywall": {"order": 5}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 6, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> Any:
        token = ctx.secret("token", required=True)
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/api/v1{path}", params=params,
                                  headers={"Authorization": f"Bearer {token or ''}", "Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Speedtest Tracker rejected the API token (HTTP {r.status}); check the token and "
                                "its 'results:read' ability")
            if r.status != 200:
                raise ConnectionError(f"Speedtest Tracker answered HTTP {r.status} for {path}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"Speedtest Tracker answered non-JSON for {path}") from None
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from Speedtest Tracker")
        return body

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        body = await self._get(ctx, "/results", {"per_page": str(HISTORY), "sort": "-created_at"})
        try:
            return self._build(ctx, sev, body.get("data"))
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Speedtest Tracker ({type(e).__name__})") from None

    def _build(self, ctx: Context, sev: Mapping[str, str], data: Any) -> Snapshot:
        if not isinstance(data, list):
            raise ValueError("list expected")
        rows = []
        for r in data:
            if not isinstance(r, dict):
                raise ValueError("result object expected")
            status = str(r.get("status") or "completed").lower()
            failed = status in ("failed", "error")
            down = _mbps(r.get("download_bits") if r.get("download_bits") is not None else
                         (r["download"] * 8 if isinstance(r.get("download"), (int, float)) else r.get("download")))
            up = _mbps(r.get("upload_bits") if r.get("upload_bits") is not None else
                       (r["upload"] * 8 if isinstance(r.get("upload"), (int, float)) else r.get("upload")))
            ping = r.get("ping")
            if ping is not None and (isinstance(ping, bool) or not isinstance(ping, (int, float))):
                raise ValueError("number expected")
            rows.append({"at": _when(r.get("created_at")), "failed": failed, "done": failed or status == "completed", "down": down, "up": up, "ping": ping})
        rows.sort(key=lambda x: -x["at"])  # newest first
        good = [x for x in rows if x["done"] and not x["failed"] and x["down"] is not None]
        done = [x for x in rows if x["done"]]  # a run still going (started, running...) or skipped is not judged
        want = int(ctx.config.get("runs", 3))
        share = float(ctx.config.get("min_share", 70)) / 100.0
        items: list[Item] = []
        facts: dict[str, Any] = {"runs": len(rows), "history_down": [round(x["down"], 1) for x in reversed(good)],
                                 "history_up": [round(x["up"] or 0.0, 1) for x in reversed(good)],
                                 "history_ping": [round(float(x["ping"] or 0), 1) for x in reversed(good)]}
        sub = {"download": ctx.config.get("subscribed_download"), "upload": ctx.config.get("subscribed_upload")}
        facts["subscribed_down"], facts["subscribed_up"] = sub["download"], sub["upload"]
        facts["min_share"] = share
        if done:
            last = done[0]
            facts.update(last_at=last["at"], last_failed=last["failed"])
        if good:
            cur = good[0]
            facts.update(down=round(cur["down"], 1), up=None if cur["up"] is None else round(cur["up"], 1),
                         ping=None if cur["ping"] is None else round(float(cur["ping"]), 1), good_at=cur["at"])
        for label, key in (("download", "down"), ("upload", "up")):
            target = sub[label]
            recent = good[:want]
            if target and len(recent) >= want and all(x[key] is not None and x[key] < share * float(target) for x in recent):
                worst = max(x[key] for x in recent)
                items.append(Item(label, label, Severity.parse(sev["slow"]),
                                  f"{want} runs below {share * 100:g}% of {float(target):g} Mbit/s (best {worst:.0f})",
                                  since=recent[-1]["at"], labels={"kind": "speed", "direction": label}))
            elif key in facts or (good and good[0][key] is not None):
                v = good[0][key] if good else None
                items.append(Item(label, label, Severity.OK, "-" if v is None else f"{v:.0f} Mbit/s",
                                  labels={"kind": "speed", "direction": label}))
        if done and done[0]["failed"]:
            items.append(Item("last_run", "last run", Severity.parse(sev["failed"]), "the last speed test failed",
                              since=done[0]["at"], labels={"kind": "run"}))
        elif done:
            items.append(Item("last_run", "last run", Severity.OK, "completed", labels={"kind": "run"}))
        if "down" in facts:
            facts["strip"] = f"{facts['down']:.0f}/{facts['up']:.0f} Mbit/s" if facts.get("up") is not None else f"{facts['down']:.0f} Mbit/s"
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        body = await self._get(ctx, "/results/latest")
        d = body.get("data")
        if d is not None and not isinstance(d, dict):
            raise ValueError("unexpected answer from Speedtest Tracker")
        return "connected; " + (f"latest result #{d.get('id', '?')}" if d else "no results yet")


# ---- widgets ---------------------------------------------------------------------------------------------------


def _fg(value: float | None, target: Any, share: float = 0.7) -> int:
    if value is None or not target:
        return C_WHITE
    return C_GREEN if value >= share * float(target) else C_YELLOW


class SummaryWidget:
    """KPI blocks: download, upload, ping of the latest completed run, and when it ran."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "down" not in f:
            notice(canvas, view, "no results" if view.items else "no data")
            return
        age = fmt_age(view.now - f["good_at"]) + " ago"
        share = float(f.get("min_share") or 0.7)
        tiles = [Tile("download", f"{f['down']:g} Mbit/s", _fg(f["down"], f.get("subscribed_down"), share),
                      f"of {f['subscribed_down']:g}" if f.get("subscribed_down") else age)]
        if f.get("up") is not None:
            tiles.append(Tile("upload", f"{f['up']:g} Mbit/s", _fg(f["up"], f.get("subscribed_up"), share),
                              f"of {f['subscribed_up']:g}" if f.get("subscribed_up") else age))
        if f.get("ping") is not None:
            tiles.append(Tile("ping", f"{f['ping']:g} ms", C_WHITE, age))
        if f.get("last_failed"):
            tiles.append(Tile("last run", "FAILED", C_YELLOW, "the latest test failed"))
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class HistoryWidget:
    """Sparklines of the latest runs (download, upload, ping) with the latest value."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("history_down"):
            notice(canvas, view, "no results" if view.items else "no data")
            return
        lines = [("down", f["history_down"], f"{f['down']:g} Mbit/s", V_SPARK),
                 ("up", f["history_up"], "-" if f.get("up") is None else f"{f['up']:g} Mbit/s", C_GREEN),
                 ("ping", f["history_ping"], "-" if f.get("ping") is None else f"{f['ping']:g} ms", C_YELLOW)]
        val_w = max(len(t) for _, _, t, _ in lines)
        for y, (name, vals, text, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, name, 4, C_DIM)
            w = canvas.w - 5 - val_w - 1
            if w > 2:
                spark(canvas, 5, y, w, vals, fg)
            canvas.text_ellipsis(max(5, canvas.w - val_w), y, text.rjust(val_w), val_w, C_WHITE)
        if canvas.h > 4 and f.get("last_at"):
            canvas.text_ellipsis(0, 4, f"{f['runs']} runs, latest {fmt_age(view.now - f['last_at'])} ago", canvas.w, C_GREY)


SpeedtestPlugin.widgets = {"summary": SummaryWidget, "history": HistoryWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
HistoryWidget.size_hints = SizeHints((32, 6), (60, 10), None, "both")
