"""npm plugin: Nginx Proxy Manager proxy hosts and certificates (docs/plugins/npm.md).

Read-only: ``GET /api/nginx/proxy-hosts`` and ``GET /api/nginx/certificates``. The only POST is the token login
(``POST /api/tokens``), which creates nothing in NPM's configuration: it exchanges the user's credentials for a
short-lived bearer token. Never creates, updates, enables, disables or deletes anything.
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_num, notice, read_capped)

SEVERITY_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"host_offline": "warn"}
MAX_BODY = 8 * 1024 * 1024
MAX_LISTED = 300


def _expiry(text: Any) -> float | None:
    """NPM writes ``2026-03-01 12:00:00`` (UTC) or ISO 8601; epoch seconds, None when it is neither."""
    if not isinstance(text, str) or not text:
        return None
    try:
        d = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


class NpmPlugin(Plugin):
    api = 1
    name = "npm"
    title = "Nginx Proxy Manager"
    category = "network"
    summary = "Nginx Proxy Manager proxy hosts and certificate expiry."
    keywords = ('reverse proxy', 'nginx', 'certificates', 'tls')
    default_interval = 120.0
    secrets = {"password": "Password of the Nginx Proxy Manager user (use a dedicated non-admin user with View Only permissions)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url", "email"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Nginx Proxy Manager URL",
                    "description": "Base URL of the admin interface, e.g. https://npm.example.com (the plugin adds /api)",
                    "x-ttywall": {"order": 1}},
            "email": {"type": "string", "title": "User (email)",
                      "description": "The NPM user that ttywall signs in as", "x-ttywall": {"order": 2}},
            "cert_warn_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 14,
                               "title": "Certificate warning", "description": "Warn when a certificate expires "
                               "in fewer days", "x-ttywall": {"order": 3, "unit": "days"}},
            "cert_crit_days": {"type": "integer", "minimum": 0, "maximum": 365, "default": 3,
                               "title": "Certificate critical", "description": "Critical when a certificate "
                               "expires in fewer days (or has expired)", "x-ttywall": {"order": 4, "unit": "days"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {"host_offline": {"enum": SEVERITY_CHOICES, "default": "warn",
                                                         "title": "host offline"}},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._token: str | None = None

    async def _login(self, ctx: Context) -> str:
        pw = ctx.secret("password", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        body = json.dumps({"identity": str(ctx.config["email"]), "secret": pw, "expiry": "1h"})
        async with ctx.http().request("POST", f"{base}/api/tokens", data=body,
                                      headers={"Content-Type": "application/json",
                                               "Accept": "application/json"}) as r:
            if r.status in (400, 401, 403):
                raise AuthError(f"Nginx Proxy Manager rejected the credentials (HTTP {r.status}); check the "
                                "user and password")
            if r.status != 200:
                raise ConnectionError(f"Nginx Proxy Manager answered HTTP {r.status} for the sign-in")
            try:
                data = await r.json(content_type=None)
            except ValueError:
                raise ValueError("Nginx Proxy Manager answered non-JSON for the sign-in") from None
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise ValueError("Nginx Proxy Manager sign-in answered without a token")
        self._token = token
        return token

    async def _get(self, ctx: Context, path: str) -> list[Mapping[str, Any]]:
        base = str(ctx.config["url"]).rstrip("/")
        for attempt in (0, 1):
            token = self._token or await self._login(ctx)
            async with ctx.http().get(f"{base}/api/nginx/{path}",
                                      headers={"Authorization": f"Bearer {token}",
                                               "Accept": "application/json"}) as r:
                if r.status == 401:
                    self._token = None
                    if attempt == 0:
                        continue  # the token expired: sign in once more
                    raise AuthError(f"Nginx Proxy Manager rejected the token (HTTP 401) for {path}")
                if r.status == 403:
                    raise AuthError(f"the Nginx Proxy Manager user may not read {path} (HTTP 403); give it "
                                    "'View Only' for proxy hosts and certificates")
                if r.status != 200:
                    raise ConnectionError(f"Nginx Proxy Manager answered HTTP {r.status} for {path}")
                raw = await read_capped(r, MAX_BODY, "the Nginx Proxy Manager answer")
            try:
                body = json.loads(raw)
            except ValueError:
                raise ValueError(f"Nginx Proxy Manager answered non-JSON for {path}") from None
            if not isinstance(body, list):
                raise ValueError(f"unexpected answer from Nginx Proxy Manager for {path}")
            return [x for x in body if isinstance(x, dict)]
        raise AssertionError("unreachable")

    async def poll(self, ctx: Context) -> Snapshot:
        now = self._now()
        hosts = await self._get(ctx, "proxy-hosts")
        certs = await self._get(ctx, "certificates")
        try:
            return self._build(ctx, now, hosts, certs)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Nginx Proxy Manager ({type(e).__name__})") from None

    def _build(self, ctx: Context, now: float, hosts: list[Mapping[str, Any]],
               certs: list[Mapping[str, Any]]) -> Snapshot:
        host_sev = Severity.parse({**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}["host_offline"])
        warn_d = int(ctx.config.get("cert_warn_days", 14))
        crit_d = int(ctx.config.get("cert_crit_days", 3))
        items: list[Item] = []
        host_rows: list[dict[str, Any]] = []
        cert_rows: list[dict[str, Any]] = []
        for h in hosts:
            names = h.get("domain_names")
            if not isinstance(names, list) or "id" not in h:
                raise ValueError("host fields missing")
            name = ", ".join(str(n) for n in names)[:80] or f"host {h['id']}"
            enabled = bool(h.get("enabled", 1))
            meta = h.get("meta") if isinstance(h.get("meta"), dict) else {}
            online = meta.get("nginx_online")
            ssl = bool(h.get("certificate_id")) and h.get("certificate_id") not in ("new",)
            if not enabled:
                state, sev, detail = "disabled", Severity.OK, "disabled"
            elif online is False:
                err = str(meta.get("nginx_err") or "")
                state, sev = "offline", host_sev
                detail = ("offline: " + err.replace("\n", " ")[:80]) if err else "offline"
            else:
                state, sev, detail = "online", Severity.OK, ""
            items.append(Item(f"host:{h['id']}", name, sev, detail,
                              labels={"kind": "npm-host", "state": state}))
            host_rows.append({"name": name, "state": state, "ssl": ssl, "ssl_forced": bool(h.get("ssl_forced")),
                              "target": f"{h.get('forward_host', '')}:{h.get('forward_port', '')}"[:60],
                              "detail": detail})
        for c in certs:
            if "id" not in c:
                raise ValueError("certificate fields missing")
            names = c.get("domain_names") if isinstance(c.get("domain_names"), list) else []
            name = str(c.get("nice_name") or ", ".join(str(n) for n in names) or f"certificate {c['id']}")[:80]
            exp = _expiry(c.get("expires_on"))
            if exp is None:
                state, sev, days, detail = "unknown", Severity.OK, None, "no expiry date"
            else:
                days = math.floor((exp - now) / 86400)
                if days < crit_d:
                    state, sev = "crit", Severity.CRIT
                elif days < warn_d:
                    state, sev = "warn", Severity.WARN
                else:
                    state, sev = "ok", Severity.OK
                detail = "expired" if exp <= now else f"expires in {days}d"
            items.append(Item(f"cert:{c['id']}", name, sev, detail, labels={"kind": "npm-cert", "state": state}))
            cert_rows.append({"name": name, "expires": exp, "days": days, "state": state,
                              "provider": str(c.get("provider") or "")[:20]})
        order = {"offline": 0, "online": 1, "disabled": 2}
        host_rows.sort(key=lambda r: (order.get(r["state"], 9), r["name"].lower()))
        cert_rows.sort(key=lambda r: (r["days"] is None, r["days"] if r["days"] is not None else 0))
        facts: dict[str, Any] = {
            "kind": "npm", "hosts_total": len(host_rows),
            "hosts_online": sum(r["state"] == "online" for r in host_rows),
            "hosts_offline": sum(r["state"] == "offline" for r in host_rows),
            "hosts_disabled": sum(r["state"] == "disabled" for r in host_rows),
            "certs_total": len(cert_rows), "certs_expiring": sum(r["state"] in ("warn", "crit") for r in cert_rows),
            "hosts": host_rows[:MAX_LISTED], "certs": cert_rows[:MAX_LISTED]}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        n = len(await self._get(ctx, "proxy-hosts"))
        return f"connected; {n} proxy host{'s' if n != 1 else ''}"


# ---- widgets ---------------------------------------------------------------------------------------------------

_HOST_FG = {"online": C_GREEN, "offline": C_RED, "disabled": C_GREY}
_CERT_FG = {"ok": C_GREEN, "warn": C_YELLOW, "crit": C_RED}


class SummaryWidget:
    """KPI blocks: hosts online and offline, certificates expiring."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "hosts_total" not in f:
            notice(canvas, view, "no data")
            return
        off, exp = f.get("hosts_offline", 0), f.get("certs_expiring", 0)
        tiles = [Tile("hosts", fmt_num(f["hosts_total"]), C_WHITE, f"{f.get('hosts_online', 0)} online"),
                 Tile("offline", fmt_num(off), C_RED if off else C_GREEN, "needs attention" if off else "none"),
                 Tile("certs", fmt_num(f.get("certs_total", 0)), C_WHITE, ""),
                 Tile("expiring", fmt_num(exp), C_YELLOW if exp else C_GREEN, "renew soon" if exp else "none")]
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class HostsWidget:
    """Table of the proxy hosts, offline first. Options: ``max`` (rows), ``only_problems``."""

    COLUMNS = (Column("STATE", 5, 10), Column("HOST", 8, 9, max_width=40), Column("SSL", 3, 4),
               Column("TARGET", 10, 3, max_width=30))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = bool(o.get("only_problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        hosts = view.facts.get("hosts")
        if not isinstance(hosts, list):
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            hosts = [h for h in hosts if h["state"] == "offline"]
        if not hosts:
            notice(canvas, view, "all hosts online" if view.facts.get("hosts_total") else "no proxy hosts")
            return
        if self.max:
            hosts = hosts[: self.max]
        rows = [(Cell(h["state"].upper(), _HOST_FG.get(h["state"], C_GREY), True), Cell(h["name"], C_WHITE),
                 Cell("yes" if h.get("ssl") else "-", C_GREEN if h.get("ssl") else C_DIM), Cell(h["target"], C_GREY))
                for h in hosts]
        draw_table(canvas, self.COLUMNS, rows)


class CertsWidget:
    """Table of the certificates, soonest expiry first. Options: ``max`` (rows), ``only_problems``."""

    COLUMNS = (Column("NAME", 8, 10, max_width=40), Column("EXPIRES", 10, 5), Column("LEFT", 5, 9, "r"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = bool(o.get("only_problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        certs = view.facts.get("certs")
        if not isinstance(certs, list):
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            certs = [c for c in certs if c["state"] in ("warn", "crit")]
        if not certs:
            notice(canvas, view, "no certificates expiring soon" if view.facts.get("certs_total") else "no certificates")
            return
        if self.max:
            certs = certs[: self.max]
        rows = []
        for c in certs:
            fg = _CERT_FG.get(c["state"], C_GREY)
            when = "-" if c["expires"] is None else datetime.fromtimestamp(c["expires"], timezone.utc).strftime("%Y-%m-%d")
            days = c["days"]
            left = "-" if days is None else ("expired" if days < 0 else f"{days}d")
            rows.append((Cell(c["name"], C_WHITE), Cell(when, C_GREY), Cell(left, fg, c["state"] != "ok")))
        draw_table(canvas, self.COLUMNS, rows)


NpmPlugin.widgets = {"summary": SummaryWidget, "hosts": HostsWidget, "certs": CertsWidget, "problems": ProblemsWidget}
HostsWidget.size_hints = SizeHints((32, 6), (60, 12), None, "both")
CertsWidget.size_hints = SizeHints((32, 6), (60, 12), None, "both")
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
