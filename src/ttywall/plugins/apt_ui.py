"""apt_ui plugin: package updates of a fleet of Debian systems as apt-ui sees them (docs/plugins/apt_ui.md).
Read-only: ``GET`` of three fixed paths, with an API token that has the ``read`` scope only. Nothing else is ever
requested; in particular not ``/api/servers/reachability``, whose ``GET`` can start SSH checks.

``/api/v1/servers`` is the source; the CVE counts and the trend are optional routes outside the versioned API, so an
answer that is refused, missing or changed leaves out that part and does not fail the source."""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Series, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile, Column
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, C_CYAN, Cell, ProblemsWidget,
                                     Tile, draw_table, draw_tiles, fmt_age, fmt_num, notice, parse_iso, read_capped,
                                     spark)

MAX_BODY = 16 * 1024 * 1024
MAX_SERVERS = 500
MAX_POINTS = 300
SERVERS = "/api/v1/servers"
CVES = "/api/security/summary"
TREND = "/api/stats/trend"
# the closed list: every request is a GET of one of these, with these fixed query parameters
ALLOWED: dict[str, dict[str, str]] = {SERVERS: {}, CVES: {}, TREND: {"days": "30"}}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"security": "warn", "updates": "info", "reboot": "warn", "unreachable": "crit",
                     "check_failed": "warn", "stale": "warn"}


def _text(v: Any, limit: int = 80) -> str:
    return " ".join(str(v or "").split())[:limit]


def _int(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or abs(v) > 10**12:
        raise ValueError("unexpected answer from apt-ui (a number is missing or not plausible)")
    return v


class AptUiPlugin(Plugin):
    api = 1
    name = "apt_ui"
    title = "apt-ui"
    category = "security"
    summary = "Pending and security package updates of a fleet of Debian systems, from apt-ui."
    keywords = ("apt", "debian", "ubuntu", "packages", "updates", "patching", "reboot", "cve")
    default_interval = 300.0
    secrets = {"token": "API token (aptui_...) with the read scope only"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "apt-ui URL",
                    "description": "e.g. https://apt.example.com (without /api)", "x-ttywall": {"order": 1}},
            "cves": {"type": "boolean", "default": True, "title": "CVE counts",
                     "description": "Open, critical and high CVEs and the median time to fix", "x-ttywall": {"order": 2}},
            "trend": {"type": "boolean", "default": True, "title": "Update history",
                      "description": "Pending and security packages of the last 30 days", "x-ttywall": {"order": 3}},
            "max_age_hours": {"type": "number", "minimum": 1, "default": 48, "title": "Last check is old after (hours)",
                              "description": "Longer than the check schedule of apt-ui (daily by default)",
                              "x-ttywall": {"order": 4}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition of a server means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    # ---- requests -----------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, part: bool = False) -> tuple[Any, str]:
        """``(answer, "")`` of one GET. With ``part`` a 401, 403 or 404 is ``(None, reason)``: the
        servers were just read with the same token, so only this route refuses it."""
        if path not in ALLOWED:  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token", required=True) or ""
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        url = str(ctx.config["url"]).rstrip("/") + path
        async with ctx.http().get(url, params=ALLOWED[path] or None, headers=headers, allow_redirects=False) as r:
            if part and r.status in (401, 403, 404):
                return None, "not available" if r.status == 404 else "not permitted"
            if r.status in (401, 403):
                raise AuthError(f"apt-ui rejected the API token (HTTP {r.status}; it needs the read scope)")
            if r.status != 200:
                raise ConnectionError(f"apt-ui answered HTTP {r.status} for {path}")
            raw = await read_capped(r, MAX_BODY, "the apt-ui answer")
        try:
            return json.loads(raw), ""
        except ValueError:
            raise ValueError("apt-ui answered non-JSON") from None

    async def _servers(self, ctx: Context) -> list[dict[str, Any]]:
        body, _ = await self._get(ctx, SERVERS)
        rows = body.get("servers") if isinstance(body, dict) else None
        need = ("id", "enabled", "reachable", "status", "packages_available", "security_packages", "reboot_required",
                "last_check")
        if not isinstance(rows, list) or any(not isinstance(r, dict) or any(k not in r for k in need) for r in rows):
            raise ValueError("unexpected answer from apt-ui for /api/v1/servers")
        return rows

    # ---- poll ---------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        rows = await self._servers(ctx)
        cfg = ctx.config
        sev = {k: Severity.parse(v) for k, v in {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}.items()}
        max_age = float(cfg.get("max_age_hours", 48)) * 3600
        now = self._now()
        count = dict.fromkeys(("up_to_date", "with_updates", "security_servers", "reboot_required", "unreachable",
                               "check_failed", "stale", "never_checked", "pending_packages", "security_packages"), 0)
        servers = [self._server(r, sev, max_age, now, count) for r in rows if r["enabled"]]
        servers.sort(key=lambda s: (-int(Severity.parse(s["level"])), -(s["security"] or 0), -(s["pending"] or 0),
                                    s["name"].lower(), s["id"]))
        facts: dict[str, Any] = {"servers_total": len(servers), **count}
        del servers[MAX_SERVERS:]  # after sorting: the worst are never the ones left out
        items = [Item(f"server/{s['id']}", s["name"], Severity.parse(s["level"]), s["detail"],
                      labels={"kind": "server"}) for s in servers]
        facts["servers"] = servers
        left: dict[str, str] = {}
        series: list[Series] = []
        if cfg.get("cves", True):
            await self._part(ctx, CVES, self._cves, "cves", facts, left, series)
        if cfg.get("trend", True):
            await self._part(ctx, TREND, self._trend, "trend", facts, left, series)
        facts["left_out"] = left
        return Snapshot(items=tuple(items), facts=facts, series=tuple(series))

    @staticmethod
    def _server(r: Mapping[str, Any], sev: Mapping[str, Severity], max_age: float, now: float,
                count: dict[str, int]) -> dict[str, Any]:
        """One enabled server: every condition that holds, the severity of the worst and its short word. A check
        that failed or never ran says nothing about packages: those are unknown, never zero."""
        sid = _int(r["id"])
        name = _text(r.get("name"), 60) or f"server {sid}"
        at = parse_iso(r["last_check"]) if r["last_check"] else None
        status = r["status"]
        pending = security = None
        found: list[tuple[Severity, str, str]] = []  # (severity, word, text), most telling first
        if r["reachable"] is False:
            count["unreachable"] += 1
            found.append((sev["unreachable"], "down", "unreachable"))
        if status == "error":
            count["check_failed"] += 1
            found.append((sev["check_failed"], "failed", "the last check failed"))
        elif status == "success":
            available = _int(r["packages_available"])
            security = _int(r["security_packages"])
            pending = available
            count["pending_packages"] += available
            count["security_packages"] += security
            if available or security:
                count["with_updates"] += 1
            elif r["reachable"] is not False and not (at and now - at.timestamp() > max_age):
                count["up_to_date"] += 1  # not on the word of an old check or of a server that is away
            if security:
                count["security_servers"] += 1
                found.append((sev["security"], "security", f"{security} security update{'s' if security > 1 else ''}"))
        elif status is None:
            count["never_checked"] += 1
            found.append((Severity.UNKNOWN, "never", "never checked"))
        else:
            found.append((Severity.UNKNOWN, "unknown", f"check status {_text(status, 20)}"))
        if at is not None and now - at.timestamp() > max_age:
            count["stale"] += 1
            found.append((sev["stale"], "old", "the last check is old"))
        if status == "success":
            if r["reboot_required"]:
                count["reboot_required"] += 1
                found.append((sev["reboot"], "reboot", "reboot required"))
            plain = (pending or 0) - (security or 0)
            if plain > 0:
                found.append((sev["updates"], "updates", f"{plain} other update{'s' if plain > 1 else ''}"))
        level, word = Severity.OK, "ok"
        if found:
            level, word, _ = max(found, key=lambda f: int(f[0]))  # max keeps the first of equals
        detail = ", ".join(f[2] for f in found) or "up to date"
        if at is not None and word in ("down", "failed", "old"):
            detail += f" (checked {at:%Y-%m-%d %H:%M} UTC)"
        return {"id": sid, "name": name, "state": word, "level": level.name.lower(), "detail": detail,
                "pending": pending, "security": security,
                "reboot": bool(r["reboot_required"]) if status == "success" else None,
                "checked": at.timestamp() if at else None}

    # ---- optional parts -----------------------------------------------------------------------------------

    async def _part(self, ctx: Context, path: str, read: Any, name: str, facts: dict[str, Any],
                    left: dict[str, str], series: list[Series]) -> None:
        try:
            body, why = await self._get(ctx, path, part=True)
            if not why:
                add, more = read(body)
                facts.update(add)
                series.extend(more)
                return
        except (ConnectionError, TimeoutError, ValueError, KeyError, TypeError, AttributeError,
                aiohttp.ClientError):
            why = "not available"
        left[name] = why

    @staticmethod
    def _cves(body: Any) -> tuple[dict[str, Any], tuple[Series, ...]]:
        facts: dict[str, Any] = {"cve_open": _int(body["open_total"]), "cve_critical": _int(body["critical"]),
                                 "cve_high": _int(body["high"]), "cve_fixed_7d": _int(body["fixed_last_7d"])}
        hours = body["median_mttr_hours"]
        if isinstance(hours, (int, float)) and not isinstance(hours, bool):  # null: apt-ui has no proof of one
            facts["cve_mttr_hours"] = float(hours)
        return facts, ()

    @staticmethod
    def _trend(body: Any) -> tuple[dict[str, Any], tuple[Series, ...]]:
        rows = body["points"]
        if not isinstance(rows, list):
            raise ValueError("no points")
        points = []
        for p in rows:
            at = parse_iso(p["recorded_at"])
            if at is not None:
                points.append((at.timestamp(), _int(p["pending_packages_total"]), _int(p["security_packages_total"])))
        points.sort()
        points = points[-MAX_POINTS:]
        facts = {"trend_pending": [p[1] for p in points], "trend_security": [p[2] for p in points]}
        series = tuple(Series(name, "pkg", tuple((p[0], float(p[i])) for p in points))
                       for name, i in (("apt.pending", 1), ("apt.security", 2)) if points)
        return facts, series

    async def test(self, ctx: Context) -> str:
        rows = await self._servers(ctx)
        return f"connected; {sum(1 for r in rows if r['enabled'])} enabled servers"


# ---- widgets ------------------------------------------------------------------------------------------------

def is_bad(level: str) -> bool:
    return Severity.parse(level) >= Severity.WARN  # as ttywall counts problems: unknown is one


_LEVEL_FG = {"ok": C_GREEN, "info": C_CYAN, "warn": C_YELLOW, "crit": C_RED, "unknown": C_GREY}


def _stale(view: SourceView, canvas: Canvas) -> Canvas:
    """A source that is not fresh says so on the first row; the rest of the widget goes below."""
    if view.status.state.value == "fresh" or canvas.h < 2:
        return canvas
    age = f" (data {fmt_age(view.age)} old)" if view.age is not None else ""
    canvas.text_ellipsis(0, 0, f"{view.status.state.value.upper()}{age}", canvas.w, C_YELLOW)
    return canvas.sub(0, 1, canvas.w, canvas.h - 1)


def _tiles_or_lines(canvas: Canvas, tiles: list[Tile]) -> None:
    """Tiles of three rows; one line each when they do not all fit."""
    cols = max(1, canvas.w // 16)
    if canvas.h >= 3 * -(-len(tiles) // cols):
        draw_tiles(canvas, tiles, 16)
        return
    rows = tiles[: canvas.h]
    for y, t in enumerate(rows):
        canvas.text_ellipsis(0, y, t.label, 15, C_DIM)
        canvas.text_ellipsis(16, y, t.value, canvas.w - 16, t.fg, bold=True)
        x = 16 + len(t.value) + 2
        if t.note and x < canvas.w:
            canvas.text_ellipsis(x, y, t.note, canvas.w - x, C_DIM)
    if len(tiles) > len(rows) and canvas.h:
        canvas.text_ellipsis(max(0, canvas.w - 4), canvas.h - 1, f"+{len(tiles) - len(rows)}", 4, C_DIM)


class SummaryWidget:
    """The fleet: servers, security updates, pending packages, reboots, unreachable and failed checks."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "servers_total" not in f:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)

        def bad(label: str, n: int, fg: int = C_YELLOW, note: str = "") -> Tile:
            return Tile(label, str(n), fg if n else C_GREEN, note)

        never = f["never_checked"]
        tiles = [
            Tile("up to date", f"{f['up_to_date']}/{f['servers_total']}",
                 C_GREEN if f["up_to_date"] == f["servers_total"] else C_WHITE,
                 f"{never} never checked" if never else ""),
            bad("security", f["security_servers"], note=f"{f['security_packages']} packages"),
            Tile("pending", str(f["pending_packages"]), C_WHITE, f"on {f['with_updates']} servers"),
            bad("reboot needed", f["reboot_required"]),
            bad("unreachable", f["unreachable"], C_RED),
            bad("failed checks", f["check_failed"]),
            bad("old checks", f["stale"]),
        ]
        if "cve_open" in f:
            tiles.append(bad("open CVEs", f["cve_open"], C_RED if f["cve_critical"] else C_YELLOW,
                             f"{f['cve_critical']} critical"))
        _tiles_or_lines(canvas, tiles)


SERVER_COLUMNS = (Column("STATE", 8, 10), Column("SERVER", 8, 9), Column("SEC", 3, 8, "r"),
                  Column("PEND", 4, 6, "r"), Column("REBOOT", 6, 4), Column("CHECKED", 7, 3, "r"),
                  Column("DETAIL", 12, 2))


class ServersWidget:
    """Every enabled server, worst first. Options: ``problems`` (only the servers with a problem)."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "problems": {"type": "boolean", "title": "Only servers with a problem"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.only = bool((options or {}).get("problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "servers" not in f:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        servers = [s for s in f["servers"] if not self.only or is_bad(s["level"])]
        if not servers:
            empty = "no problems" if self.only and f["servers"] else "no enabled servers"
            canvas.text_ellipsis(0, 0, empty, canvas.w, C_GREEN if empty == "no problems" else C_GREY)
            return

        def num(n: int | None, fg: int) -> Cell:
            return Cell("-" if n is None else str(n), fg if n else C_GREY, bool(n) and fg != C_GREY)

        rows = [(Cell(s["state"].upper(), _LEVEL_FG.get(s["level"], C_GREY), True), Cell(s["name"], C_WHITE),
                 num(s["security"], C_YELLOW), num(s["pending"], C_WHITE),
                 Cell("yes", C_YELLOW) if s["reboot"] else "-",
                 fmt_age(view.now - s["checked"]) if s["checked"] else "-", s["detail"]) for s in servers]
        draw_table(canvas, SERVER_COLUMNS, rows)


class CvesWidget:
    """Open CVEs of the fleet by severity, fixed in seven days and the median time to fix."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "servers_total" not in f:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        if "cve_open" not in f:
            why = (f.get("left_out") or {}).get("cves") or "off (option cves)"
            canvas.text_ellipsis(0, 0, f"CVE counts: {why}", canvas.w, C_GREY)
            return
        hours = f.get("cve_mttr_hours")
        fix = "--" if hours is None else f"{hours:g} h" if hours < 48 else f"{hours / 24:.1f} d"
        _tiles_or_lines(canvas, [
            Tile("critical", str(f["cve_critical"]), C_RED if f["cve_critical"] else C_GREEN),
            Tile("high", str(f["cve_high"]), C_YELLOW if f["cve_high"] else C_GREEN),
            Tile("open CVEs", str(f["cve_open"]), C_WHITE),
            Tile("fixed 7 days", str(f["cve_fixed_7d"]), C_WHITE),
            Tile("time to fix", fix, C_WHITE, "median"),
        ])


class TrendWidget:
    """Pending and security packages of the last 30 days."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "servers_total" not in f:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        if not f.get("trend_pending"):
            why = (f.get("left_out") or {}).get("trend")
            if not why:
                why = "no history yet" if "trend_pending" in f else "off (option trend)"
            canvas.text_ellipsis(0, 0, f"history: {why}", canvas.w, C_GREY)
            return
        y = 0
        for key, label in (("trend_security", "security"), ("trend_pending", "pending")):
            if y >= canvas.h:
                break
            values = f[key]
            canvas.text_ellipsis(0, y, label, 9, C_DIM)
            canvas.text_ellipsis(10, y, f"{fmt_num(values[-1])} packages, peak {fmt_num(max(values))}",
                                 canvas.w - 10, C_WHITE)
            if y + 1 < canvas.h:
                spark(canvas, 0, y + 1, canvas.w, values[-canvas.w:], unit="pkg")
            y += 3


AptUiPlugin.widgets = {"summary": SummaryWidget, "servers": ServersWidget, "cves": CvesWidget, "trend": TrendWidget,
                       "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((40, 8), (64, 6), (130, 12), "both")
ServersWidget.size_hints = SizeHints((40, 4), (90, 12), None, "both")
CvesWidget.size_hints = SizeHints((40, 5), (80, 3), (80, 12), "both")
TrendWidget.size_hints = SizeHints((40, 5), (80, 5), (160, 12), "both")
