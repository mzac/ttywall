"""traefik plugin: router, service and middleware errors from the Traefik API (docs/plugins/traefik.md).
Read-only: only ``GET /api/http/{routers,services,middlewares}`` and ``GET /api/overview``."""

from __future__ import annotations

import base64
import fnmatch
import json
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, SourceView
from ttywall.plugin_api import Snapshot, TermProfile
import ttywall.plugins._uptime as U
from ttywall.plugins._common import (C_CYAN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_num, notice, read_capped)

SEVERITY_DEFAULTS = {"warning": "warn", "error": "warn", "server_down": "warn"}
MAX_BODY = 8 * 1024 * 1024
PER_PAGE = 500
MAX_PAGES = 20
MAX_LISTED = 200
KINDS = (("router", "routers"), ("service", "services"), ("middleware", "middlewares"))
_USERINFO = re.compile(r"(?<=://)[^/@\s]*@")


def _endpoints(proto: str) -> tuple[tuple[str, str], ...]:
    """UDP has no middlewares in Traefik; asking for them would answer 404."""
    return KINDS[:2] if proto == "udp" else KINDS


def _text(v: Any, n: int = 100) -> str:
    return " ".join(str(v).split())[:n]


class TraefikPlugin(Plugin):
    api = 1
    name = "traefik"
    title = "Traefik"
    category = "network"
    summary = "Router, service and middleware errors from the Traefik API."
    keywords = ("proxy", "ingress", "routers", "services", "reverse proxy")
    default_interval = 60.0
    secrets = {"token": "Bearer token, only when the API sits behind an authenticating proxy (optional)",
               "password": "Password for HTTP basic authentication (optional, with username)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Traefik API URL",
                    "description": "Base URL of the API entry point, e.g. http://traefik.example.com:8080",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "maxLength": 100, "title": "User name",
                         "description": "Only for HTTP basic authentication (with the password secret)",
                         "x-ttywall": {"order": 2}},
            "ignore": {"type": "array", "items": {"type": "string", "maxLength": 120}, "maxItems": 50,
                       "title": "Ignore",
                       "description": "Names to leave out (patterns with *), e.g. dashboard@internal, *@file",
                       "x-ttywall": {"order": 3}},
            "tcp_udp": {"type": "boolean", "default": False, "title": "Also TCP and UDP",
                        "description": "Also count TCP routers and services (more requests)",
                        "x-ttywall": {"order": 4, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "warning": {"enum": U.SEV_CHOICES, "default": "warn", "title": "status warning"},
                             "error": {"enum": U.SEV_CHOICES, "default": "warn", "title": "status disabled (error)"},
                             "server_down": {"enum": U.SEV_CHOICES, "default": "warn",
                                             "title": "a service server is down"}},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def _headers(self, ctx: Context) -> dict[str, str]:
        h = {"Accept": "application/json"}
        token, user, pw = ctx.secret("token"), ctx.config.get("username"), ctx.secret("password")
        if token:
            h["Authorization"] = f"Bearer {token}"
        elif user and pw:
            h["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        return h

    async def _get(self, ctx: Context, path: str, missing_ok: bool = False) -> tuple[Any, Mapping[str, str]]:
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", headers=self._headers(ctx)) as r:
            if r.status == 404 and missing_ok:
                return [], {"next": ""}
            if r.status in (401, 403):
                raise AuthError(f"Traefik rejected the request (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Traefik answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Traefik answer")
            nxt = r.headers.get("X-Next-Page", "")
        try:
            return json.loads(raw), {"next": nxt}
        except ValueError:
            raise ValueError("Traefik answered non-JSON") from None

    async def _list(self, ctx: Context, proto: str, what: str) -> list[Mapping[str, Any]]:
        out: list[Mapping[str, Any]] = []
        page = 1
        while page <= MAX_PAGES:
            # TCP/UDP endpoints are missing on older Traefik versions (e.g. TCP middlewares before 2.5).
            body, hdr = await self._get(ctx, f"/api/{proto}/{what}?page={page}&per_page={PER_PAGE}",
                                        missing_ok=proto != "http")
            if not isinstance(body, list):
                raise ValueError("unexpected answer from Traefik")
            out += [e for e in body if isinstance(e, dict)]
            try:
                nxt = int(hdr["next"])
            except ValueError:
                break
            if nxt <= page:
                break
            page = nxt
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ignore = [str(g) for g in ctx.config.get("ignore") or []]
        protos = ["http"] + (["tcp", "udp"] if ctx.config.get("tcp_udp") else [])
        items: list[Item] = []
        listed: list[dict[str, str]] = []
        counts = {k: {"total": 0, "problems": 0} for k, _ in KINDS}
        try:
            for proto in protos:
                for kind, what in _endpoints(proto):
                    for e in await self._list(ctx, proto, what):
                        name = _text(e.get("name") or "", 120)
                        if not name or any(fnmatch.fnmatchcase(name, p) for p in ignore):
                            continue
                        label = kind if proto == "http" else f"{proto} {kind}"
                        counts[kind]["total"] += 1
                        status = str(e.get("status") or "enabled").lower()
                        problems: list[tuple[str, str]] = []
                        if status != "enabled":
                            errs = e.get("error")
                            first = _text(errs[0]) if isinstance(errs, list) and errs else ""
                            key = "warning" if status == "warning" else "error"
                            problems.append((key, first or ("warning" if key == "warning" else status)))
                        down = e.get("serverStatus")
                        if isinstance(down, dict):
                            bad = sorted(str(u) for u, s in down.items() if str(s).upper() != "UP")
                            if bad:
                                problems.append(("server_down", f"{len(bad)}/{len(down)} servers down: "
                                                 f"{_text(_USERINFO.sub('', bad[0]), 60)}"))
                        if not problems:
                            continue
                        counts[kind]["problems"] += 1
                        level = max((Severity.parse(sev.get(k, "warn")) for k, _ in problems), key=int)
                        detail = "; ".join(d for _, d in problems)[:120]
                        ikey = f"{label}:{name}"
                        items.append(Item(ikey, f"{label} {name}", level, detail,
                                          labels={"kind": "traefik", "object": kind, "state": problems[0][0]}))
                        listed.append({"kind": label, "name": name, "state": problems[0][0],
                                       "severity": level.name.lower(), "detail": detail[:60]})
        except (KeyError, TypeError, AttributeError) as err:
            raise ValueError(f"unexpected answer from Traefik ({type(err).__name__})") from None
        listed.sort(key=lambda m: (-int(Severity.parse(m["severity"])), m["kind"], m["name"].lower()))
        facts: dict[str, Any] = {"problems": len(items), "entries": listed[:MAX_LISTED]}
        for kind, what in KINDS:
            facts[f"{what}_total"] = counts[kind]["total"]
            facts[f"{what}_problems"] = counts[kind]["problems"]
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        body, _ = await self._get(ctx, "/api/overview")
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from Traefik")
        h = body.get("http") if isinstance(body.get("http"), dict) else {}
        r = h.get("routers") if isinstance(h.get("routers"), dict) else {}
        n = r.get("total")
        return "connected" + (f"; {n} routers" if isinstance(n, int) else "")


class SummaryWidget:
    """KPI blocks: routers, services, middlewares with their problem counts."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "routers_total" not in f:
            notice(canvas, view, "no data")
            return
        tiles = []
        for kind, what in KINDS:
            bad = f.get(f"{what}_problems", 0)
            tiles.append(Tile(what, fmt_num(f.get(f"{what}_total", 0)), C_WHITE,
                              f"{bad} with errors" if bad else "all fine"))
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 20)


SEV_FG = {"crit": C_RED, "warn": C_YELLOW, "info": C_CYAN, "ok": C_GREY}


class EntriesWidget:
    """Table of the routers, services and middlewares with errors. Option ``max`` limits the rows."""

    COLUMNS = (Column("KIND", 6, 5), Column("NAME", 8, 9, max_width=44), Column("DETAIL", 10, 3))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("entries")
        if not isinstance(rows, list):
            notice(canvas, view, "no data")
            return
        if not rows:
            notice(canvas, view, "no errors")
            return
        if self.max:
            rows = rows[: self.max]
        draw_table(canvas, self.COLUMNS, [(Cell(m["kind"], SEV_FG.get(str(m.get("severity")), C_YELLOW), True),
                                           Cell(m["name"], C_WHITE), Cell(m["detail"], C_GREY)) for m in rows])


TraefikPlugin.widgets = {"summary": SummaryWidget, "entries": EntriesWidget, "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
EntriesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
