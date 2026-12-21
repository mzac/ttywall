"""hdhomerun plugin: SiliconDust HDHomeRun network tuner (docs/plugins/hdhomerun.md).

Read-only: only ``GET /discover.json``, ``GET /status.json`` and ``GET /lineup_status.json``. It never starts a
channel scan (``POST /lineup.post``) and never opens a stream.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, notice, read_capped)

SEVERITY_DEFAULTS = {"upgrade": "info", "poor_signal": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_BODY = 1024 * 1024
MAX_TUNERS = 32


class _HttpStatus(ConnectionError):
    pass


def _pct(v: Any) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return max(0, min(100, int(v)))


def _text(v: Any, n: int = 40) -> str:
    return "".join(c for c in str(v or "") if c.isprintable())[:n]


class HdHomeRunPlugin(Plugin):
    api = 1
    name = "hdhomerun"
    title = "HDHomeRun"
    category = "media"
    summary = "HDHomeRun tuners in use, signal quality, firmware and lineup scan."
    keywords = ('tv', 'tuner', 'antenna', 'dvr', 'silicondust')
    default_interval = 30.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Device URL",
                    "description": "Base URL of the tuner on the LAN, e.g. http://hdhomerun.example.net "
                                   "(the device has no authentication)", "x-ttywall": {"order": 1}},
            "strength_warn": {"type": "integer", "minimum": 0, "maximum": 100, "default": 40,
                              "title": "Signal strength warning",
                              "description": "Warn when an active tuner's signal strength is below this",
                              "x-ttywall": {"order": 2, "unit": "%"}},
            "quality_warn": {"type": "integer", "minimum": 0, "maximum": 100, "default": 60,
                             "title": "Signal quality warning",
                             "description": "Warn when an active tuner's signal quality is below this",
                             "x-ttywall": {"order": 3, "unit": "%"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    async def _get(self, ctx: Context, path: str) -> Any:
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", headers={"Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"HDHomeRun (or a proxy in front of it) rejected the request (HTTP {r.status})")
            if r.status != 200:
                raise _HttpStatus(f"HDHomeRun answered HTTP {r.status} for {path}")
            raw = await read_capped(r, MAX_BODY, "the HDHomeRun answer")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"HDHomeRun answered non-JSON for {path}") from None

    async def _fetch(self, ctx: Context) -> tuple[Mapping[str, Any], list[Any], Mapping[str, Any] | None]:
        disc = await self._get(ctx, "/discover.json")
        if not isinstance(disc, dict):
            raise ValueError("unexpected answer from HDHomeRun for /discover.json")
        status = await self._get(ctx, "/status.json")
        if not isinstance(status, list):
            raise ValueError("unexpected answer from HDHomeRun for /status.json")
        try:  # older models and the Prime have no lineup_status.json
            lineup = await self._get(ctx, "/lineup_status.json")
        except _HttpStatus:
            lineup = None
        return disc, status, lineup if isinstance(lineup, dict) else None

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        disc, status, lineup = await self._fetch(ctx)
        try:
            return self._build(ctx, sev, disc, status, lineup)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from HDHomeRun ({type(e).__name__})") from None

    def _build(self, ctx: Context, sev: Mapping[str, str], disc: Mapping[str, Any], status: list[Any],
               lineup: Mapping[str, Any] | None) -> Snapshot:
        smin = int(ctx.config.get("strength_warn", 40))
        qmin = int(ctx.config.get("quality_warn", 60))
        firmware = _text(disc.get("FirmwareVersion"), 30)
        model = _text(disc.get("ModelNumber"), 30)
        if not (firmware or model or disc.get("TunerCount")):
            raise ValueError("discover.json has no device fields")
        upgrade = _text(disc.get("UpgradeAvailable"), 30)
        items: list[Item] = []
        tuners: list[dict[str, Any]] = []
        seen: set[str] = set()
        for e in status[:MAX_TUNERS]:
            if not isinstance(e, dict):
                continue
            res = _text(e.get("Resource"), 16)
            if not res.startswith("tuner") or res in seen:
                continue
            seen.add(res)
            t: dict[str, Any] = {"name": res, "active": False}
            freq = e.get("Frequency")
            if "VctNumber" in e or "VctName" in e or isinstance(freq, (int, float)) and freq:
                t.update(active=True, channel=_text(e.get("VctNumber"), 10), callsign=_text(e.get("VctName"), 20),
                         mhz=round(freq / 1e6, 1) if isinstance(freq, (int, float)) and not isinstance(freq, bool)
                         else None, strength=_pct(e.get("SignalStrengthPercent")),
                         quality=_pct(e.get("SignalQualityPercent")),
                         symbol=_pct(e.get("SymbolQualityPercent")))
                rate = e.get("NetworkRate")
                if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate >= 0:
                    t["mbps"] = round(rate / 1e6, 1)  # the device reports bits per second
            tuners.append(t)
        for t in tuners:
            lb = {"kind": "hdhomerun", "tuner": t["name"]}
            if not t["active"]:
                items.append(Item(f"{t['name']}/signal", f"{t['name']}: signal", Severity.OK, "idle", labels=lb))
                continue
            low = []
            if t.get("strength") is not None and t["strength"] < smin:
                low.append(f"strength {t['strength']}% (below {smin}%)")
            if t.get("quality") is not None and t["quality"] < qmin:
                low.append(f"quality {t['quality']}% (below {qmin}%)")
            chan = _chan(t)
            if low:
                items.append(Item(f"{t['name']}/signal", f"{t['name']}: signal", Severity.parse(sev["poor_signal"]),
                                  f"poor signal on {chan}: " + ", ".join(low), labels=lb))
            else:
                items.append(Item(f"{t['name']}/signal", f"{t['name']}: signal", Severity.OK,
                                  f"{chan}, strength {_pc(t.get('strength'))}, quality {_pc(t.get('quality'))}",
                                  labels=lb))
        lb = {"kind": "hdhomerun"}
        if upgrade:
            items.append(Item("firmware", "firmware", Severity.parse(sev["upgrade"]),
                              f"upgrade available: {upgrade} (running {firmware or '?'})", labels=lb))
        else:
            items.append(Item("firmware", "firmware", Severity.OK, firmware or "unknown", labels=lb))
        count = disc.get("TunerCount")
        total = int(count) if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else len(tuners)
        facts: dict[str, Any] = {
            "kind": "hdhomerun", "name": _text(disc.get("FriendlyName"), 40), "model": model,
            "firmware": firmware, "upgrade": upgrade or None, "tuners_total": total,
            "tuners_in_use": sum(1 for t in tuners if t["active"]), "tuners": tuners,
            "strength_warn": smin, "quality_warn": qmin}
        if lineup is not None:
            facts["scan"] = {"running": bool(lineup.get("ScanInProgress")),
                             "progress": _pct(lineup.get("Progress")), "found": _pct_count(lineup.get("Found")),
                             "source": _text(lineup.get("Source"), 20)}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        disc = await self._get(ctx, "/discover.json")
        if not isinstance(disc, dict):
            raise ValueError("unexpected answer from HDHomeRun for /discover.json")
        count = disc.get("TunerCount")
        count = count if isinstance(count, int) and not isinstance(count, bool) else "?"
        return (f"connected; {_text(disc.get('ModelNumber')) or 'HDHomeRun'}, firmware "
                f"{_text(disc.get('FirmwareVersion')) or '?'}, {count} tuners")


def _pct_count(v: Any) -> int | None:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _chan(t: Mapping[str, Any]) -> str:
    """Channel number and call sign, else the frequency, else a dash."""
    name = " ".join(x for x in (t.get("channel"), t.get("callsign")) if x)
    if name:
        return name
    return f"{t['mhz']:g} MHz" if isinstance(t.get("mhz"), (int, float)) and t["mhz"] > 0 else "-"


def _sig_fg(v: Any, floor: int) -> int:
    if not isinstance(v, int):
        return C_GREY
    return C_YELLOW if v < floor else C_GREEN


def _floor(v: Any, default: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _pc(v: Any) -> str:
    return f"{v}%" if isinstance(v, int) else "-"


def _scan_word(f: Mapping[str, Any]) -> str:
    s = f.get("scan")
    if not isinstance(s, dict):
        return "n/a"
    if s.get("running"):
        return "scanning" + (f" {s['progress']}%" if s.get("progress") is not None else "")
    return "idle"


class TunersWidget:
    """One row per tuner: channel, signal strength, quality, symbol quality, network rate. Renders from 40x8."""

    COLUMNS = (Column("TUNER", 5, 9, max_width=10), Column("CHANNEL", 7, 8, max_width=26),
               Column("SIG", 3, 6, "r"), Column("QUAL", 4, 6, "r"), Column("SYM", 3, 3, "r"),
               Column("RATE", 4, 2, "r"))

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "only_active": {"type": "boolean", "title": "Only tuners in use"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.only_active = bool((options or {}).get("only_active"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        tuners = view.facts.get("tuners")
        if not isinstance(tuners, list):
            notice(canvas, view, "no data")
            return
        old = C_GREY if view.status.state.value != "fresh" else C_WHITE
        smin, qmin = _floor(view.facts.get("strength_warn"), 40), _floor(view.facts.get("quality_warn"), 60)
        rows = []
        for t in tuners:
            if self.only_active and not t.get("active"):
                continue
            if not t.get("active"):
                rows.append((Cell(t["name"], old), Cell("idle", C_DIM), "", "", "", ""))
                continue
            chan = _chan(t)
            rows.append((Cell(t["name"], old), Cell(chan, C_WHITE),
                         Cell(_pc(t.get("strength")), _sig_fg(t.get("strength"), smin) if old == C_WHITE else old),
                         Cell(_pc(t.get("quality")), _sig_fg(t.get("quality"), qmin) if old == C_WHITE else old),
                         Cell(_pc(t.get("symbol")), old),
                         Cell(f"{t['mbps']:g}M" if "mbps" in t else "-", old)))
        if not rows:
            notice(canvas, view, "no tuner in use")
            return
        draw_table(canvas, self.COLUMNS, rows)


class SummaryWidget:
    """KPI blocks: tuners in use, firmware, lineup scan."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "tuners_total" not in f:
            notice(canvas, view, "no data")
            return
        used, total = f.get("tuners_in_use", 0), f.get("tuners_total", 0)
        worst = any(i.severity >= Severity.WARN for i in view.items)
        tiles = [Tile("device", "PROBLEM" if worst else "OK", C_RED if worst else C_GREEN,
                      f.get("name") or f.get("model") or "")]
        tiles.append(Tile("tuners", f"{used}/{total}", C_WHITE, "in use"))
        fw = f.get("firmware") or "?"
        tiles.append(Tile("firmware", fw[:12], C_YELLOW if f.get("upgrade") else C_WHITE,
                          f"upgrade {f['upgrade']}" if f.get("upgrade") else "up to date"))
        scan = f.get("scan") if isinstance(f.get("scan"), dict) else {}
        found = scan.get("found")
        tiles.append(Tile("lineup scan", _scan_word(f), C_WHITE if scan else C_GREY,
                          f"{found} found" if scan.get("running") and found is not None else scan.get("source") or ""))
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


HdHomeRunPlugin.widgets = {"summary": SummaryWidget, "tuners": TunersWidget, "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (60, 6), (100, 12), "both")
TunersWidget.size_hints = SizeHints((32, 8), (70, 10), None, "both")
