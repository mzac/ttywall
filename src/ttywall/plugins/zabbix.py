"""zabbix plugin: active problems and host availability from the Zabbix JSON-RPC API (docs/plugins/zabbix.md).

Polling only. Read-only: the plugin talks JSON-RPC over POST (that is how Zabbix defines every call) but only ever
sends methods from ``ALLOWED_METHODS``: reads, plus ``user.login`` when a password is configured instead of an API
token. It never acknowledges, closes, or changes anything in Zabbix (no ``event.acknowledge``).
"""

from __future__ import annotations

import fnmatch
import json
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, draw_table, fmt_age,
                                     notice, read_capped)

# The only JSON-RPC methods this plugin ever sends. Everything else (event.acknowledge, *.update, *.delete,
# user.logout, ...) raises before a request is made.
ALLOWED_METHODS = frozenset({"apiinfo.version", "user.login", "problem.get", "trigger.get", "host.get",
                             "hostgroup.get", "maintenance.get"})

LEVELS = ("not_classified", "information", "warning", "average", "high", "disaster")  # Zabbix severity 0..5
SEVERITY_DEFAULTS = {"not_classified": "info", "information": "info", "warning": "warn", "average": "warn",
                     "high": "crit", "disaster": "crit", "host_unavailable": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_PROBLEMS = 500
MAX_HOST_ITEMS = 200  # unavailable hosts become items up to this many; the facts still count all of them
MAX_MAINTENANCES = 20  # listed in the facts, with the option maintenance_details
MAINTENANCE_RETRY = 3600.0  # seconds before maintenance.get is tried again after a refusal
MAX_BODY = 16 * 1024 * 1024  # one JSON-RPC answer (host.get on a large installation is the biggest)
IFACE_WORD = {1: "agent", 2: "SNMP", 3: "IPMI", 4: "JMX"}  # interface.type


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _auth_text(data: str) -> bool:
    t = data.lower()
    return any(s in t for s in ("not authori", "session terminated", "incorrect user name", "api token",
                                "no permissions", "re-login"))


def _tag_filter(lines: Any) -> list[dict[str, Any]]:
    """'tag', 'tag=value' (exact) or 'tag~value' (contains) per line -> problem.get tags."""
    out = []
    for raw in lines or []:
        s = str(raw).strip()
        if not s:
            continue
        if "~" in s:
            tag, value = s.split("~", 1)
            out.append({"tag": tag.strip(), "value": value.strip(), "operator": 0})
        elif "=" in s:
            tag, value = s.split("=", 1)
            out.append({"tag": tag.strip(), "value": value.strip(), "operator": 1})
        else:
            out.append({"tag": s, "value": "", "operator": 4})  # "exists"
    return out


class ZabbixPlugin(Plugin):
    api = 1
    name = "zabbix"
    title = "Zabbix"
    category = "monitoring"
    summary = "Active problems and host availability from Zabbix."
    keywords = ("monitoring", "triggers", "nms")
    default_interval = 60.0
    secrets = {"token": "API token of a dedicated user with read access (Zabbix 6.4 and later)",
               "password": "Password of the user, only when no API token is used (user.login)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Zabbix URL",
                    "description": "Base URL of the frontend, e.g. https://zabbix.example.com (the plugin adds "
                                   "/api_jsonrpc.php)", "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "User name",
                         "description": "Only with the password secret instead of an API token (user.login)",
                         "x-ttywall": {"order": 2, "advanced": True}},
            "host_groups": {"type": "array", "items": {"type": "string"}, "title": "Host groups",
                            "description": "One per line, * globs (Servers/*). Only problems and hosts of these "
                                           "groups; empty = all", "x-ttywall": {"order": 3}},
            "tags": {"type": "array", "items": {"type": "string"}, "title": "Problem tags",
                     "description": "One per line: 'tag' (exists), 'tag=value' (equals) or 'tag~value' (contains); "
                                    "a problem needs to match any", "x-ttywall": {"order": 4}},
            "min_severity": {"enum": list(LEVELS), "default": "not_classified", "title": "Minimum severity",
                             "description": "Zabbix severities below this are not shown",
                             "x-ttywall": {"order": 5}},
            "suppressed": {"enum": ["ack", "show", "hide"], "default": "ack", "title": "Maintenance / suppressed",
                           "description": "Problems suppressed by a maintenance: ack = shown as acknowledged (no "
                                          "flashing), show = like any other, hide = left out",
                           "x-ttywall": {"order": 6}},
            "hosts": {"type": "boolean", "default": True, "title": "Read hosts",
                      "description": "Ask host.get for the availability summary (one extra request)",
                      "x-ttywall": {"order": 7, "advanced": True}},
            "maintenance_details": {"type": "boolean", "default": False, "title": "Maintenance details",
                                    "description": "Name and end of the maintenances that hosts are in "
                                                   "(maintenance.get, only when a host is in one; needs Read hosts)",
                                    "x-ttywall": {"order": 7, "advanced": True}},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PROBLEMS, "default": 200,
                      "title": "Problem limit", "description": "At most this many problems per poll, newest first",
                      "x-ttywall": {"order": 8, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each Zabbix severity (and an unavailable host) means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 9, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._session: str | None = None
        self._no_maintenance_until = 0.0

    # -- JSON-RPC -------------------------------------------------------------------------------------------

    def _endpoint(self, ctx: Context) -> str:
        base = str(ctx.config["url"]).rstrip("/")
        return base if base.endswith(".php") else f"{base}/api_jsonrpc.php"

    async def _rpc(self, ctx: Context, method: str, params: Any, *, auth: bool = True) -> Any:
        if method not in ALLOWED_METHODS:  # checked here too, so even the retry below cannot send another method
            raise ValueError(f"method {method!r} is not allowed (zabbix is read-only)")
        relogin = auth and not ctx.secret("token") and self._session is not None
        try:
            return await self._call(ctx, method, params, auth=auth)
        except AuthError:
            if not relogin:
                raise
        # a cached user.login session ran out (Zabbix ends idle sessions): log in again once, then give up
        return await self._call(ctx, method, params, auth=auth)

    async def _call(self, ctx: Context, method: str, params: Any, *, auth: bool) -> Any:
        if method not in ALLOWED_METHODS:  # the read-only guarantee: nothing outside the list leaves the process
            raise ValueError(f"method {method!r} is not allowed (zabbix is read-only)")
        headers = {"Content-Type": "application/json-rpc", "Accept": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + await self._credential(ctx)
        body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1})
        async with ctx.http().request("POST", self._endpoint(ctx), data=body, headers=headers) as r:
            if r.status in (401, 403):
                self._session = None
                raise AuthError(f"Zabbix rejected the credentials (HTTP {r.status}); check the API token and that "
                                "its user has read access")
            if r.status != 200:
                raise ConnectionError(f"Zabbix answered HTTP {r.status} for {method}")
            raw = await read_capped(r, MAX_BODY, f"the Zabbix answer to {method}")
        try:
            doc = json.loads(raw)
        except ValueError:
            raise ValueError(f"Zabbix answered non-JSON for {method}") from None
        if not isinstance(doc, dict):
            raise ValueError(f"unexpected answer from Zabbix for {method}")
        err = doc.get("error")
        if err is not None:
            e = err if isinstance(err, dict) else {}
            data, msg = str(e.get("data") or ""), str(e.get("message") or "")
            if _auth_text(data) or _auth_text(msg):
                self._session = None
                raise AuthError("Zabbix rejected the credentials: " + (data or msg)[:100])
            raise ValueError(f"Zabbix error {e.get('code', '?')} for {method}: {(data or msg)[:100]}")
        if "result" not in doc:
            raise ValueError(f"unexpected answer from Zabbix for {method}")
        return doc["result"]

    async def _credential(self, ctx: Context) -> str:
        token = ctx.secret("token")
        if token:
            return token
        if self._session:
            return self._session
        user = str(ctx.config.get("username") or "")
        if not user:  # no token and no user: say what is missing (raises ConfigError for a missing token)
            ctx.secret("token", required=True)
        password = ctx.secret("password", required=True)
        res = await self._call(ctx, "user.login", {"username": user, "password": password}, auth=False)
        if not isinstance(res, str) or not res:
            raise ValueError("unexpected answer from Zabbix for user.login")
        self._session = res
        return res

    # -- poll -----------------------------------------------------------------------------------------------

    async def _group_ids(self, ctx: Context) -> list[str] | None:
        patterns = [str(p).strip().lower() for p in (ctx.config.get("host_groups") or []) if str(p).strip()]
        if not patterns:
            return None
        groups = await self._rpc(ctx, "hostgroup.get", {"output": ["groupid", "name"]})
        if not isinstance(groups, list):
            raise ValueError("list expected")
        ids = [str(g["groupid"]) for g in groups
               if any(fnmatch.fnmatchcase(str(g["name"]).lower(), p) for p in patterns)]
        if not ids:
            raise ValueError("no Zabbix host group matches the option host_groups")
        return ids

    async def poll(self, ctx: Context) -> Snapshot:
        now = self._now()
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        gids = await self._group_ids(ctx)
        floor = LEVELS.index(str(ctx.config.get("min_severity") or "not_classified"))
        params: dict[str, Any] = {"output": "extend", "source": 0, "object": 0, "recent": False,
                                  "selectTags": ["tag", "value"], "sortfield": ["eventid"], "sortorder": "DESC",
                                  "limit": min(MAX_PROBLEMS, _int(ctx.config.get("limit"), 200)),
                                  "severities": list(range(floor, 6))}
        if gids:
            params["groupids"] = gids
        tags = _tag_filter(ctx.config.get("tags"))
        if tags:
            params["tags"] = tags
            params["evaltype"] = 2  # or
        mode = str(ctx.config.get("suppressed") or "ack")
        if mode == "hide":
            params["suppressed"] = False
        problems = await self._rpc(ctx, "problem.get", params)
        if not isinstance(problems, list):
            raise ValueError("list expected")
        try:
            trig_ids = sorted({str(p["objectid"]) for p in problems})
        except (KeyError, TypeError) as e:
            raise ValueError(f"unexpected answer from Zabbix ({type(e).__name__})") from None
        hosts_of: dict[str, str] = {}
        if trig_ids:
            trigs = await self._rpc(ctx, "trigger.get", {"triggerids": trig_ids, "output": ["triggerid"],
                                                         "selectHosts": ["hostid", "name"]})
            if not isinstance(trigs, list):
                raise ValueError("list expected")
            try:
                for t in trigs:
                    hs = t.get("hosts") or []
                    hosts_of[str(t["triggerid"])] = ", ".join(str(h.get("name") or "?") for h in hs[:2]) or "?"
            except (KeyError, TypeError, AttributeError) as e:
                raise ValueError(f"unexpected answer from Zabbix ({type(e).__name__})") from None
        hosts = None
        if ctx.config.get("hosts", True):
            hp: dict[str, Any] = {"output": ["hostid", "name", "status", "maintenance_status", "active_available"],
                                  "selectInterfaces": ["type", "available"], "monitored_hosts": True}
            if gids:
                hp["groupids"] = gids
            if ctx.config.get("maintenance_details"):
                hp["output"] = [*hp["output"], "maintenanceid"]
            hosts = await self._rpc(ctx, "host.get", hp)
        maints = await self._maintenances(ctx, hosts) if ctx.config.get("maintenance_details") else {}
        try:
            return self._build(sev, now, mode, problems, hosts_of, hosts, len(problems) >= params["limit"],
                               maints)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Zabbix ({type(e).__name__})") from None

    async def _maintenances(self, ctx: Context, hosts: Any) -> dict[str, tuple[str, int]]:
        """``{maintenanceid: (name, active_till)}`` of the maintenances that hosts are in. Extra detail only: a user
        whose role may not call maintenance.get loses the names, not the source."""
        ids = sorted({str(h.get("maintenanceid")) for h in (hosts if isinstance(hosts, list) else [])
                      if isinstance(h, dict) and _int(h.get("maintenance_status")) == 1 and h.get("maintenanceid")})
        if not ids or self._now() < self._no_maintenance_until:
            return {}
        session = self._session  # host.get just worked with it: a refusal here says nothing about the session
        try:
            rows = await self._call(ctx, "maintenance.get",
                                    {"output": ["maintenanceid", "name", "active_till"], "maintenanceids": ids},
                                    auth=True)
        except (AuthError, ValueError):
            self._session = session
            self._no_maintenance_until = self._now() + MAINTENANCE_RETRY
            return {}
        return {str(m["maintenanceid"]): (str(m.get("name") or "maintenance")[:60], _int(m.get("active_till")))
                for m in (rows if isinstance(rows, list) else []) if isinstance(m, dict) and "maintenanceid" in m}

    def _build(self, sev: Mapping[str, str], now: float, mode: str, problems: Any, hosts_of: Mapping[str, str],
               hosts: Any, truncated: bool = False,
               maints: Mapping[str, tuple[str, int]] | None = None) -> Snapshot:
        items: list[Item] = []
        counts = {k: 0 for k in LEVELS}
        acked = 0
        for p in problems:
            level = min(5, max(0, _int(p.get("severity"))))
            suppressed = _int(p.get("suppressed")) == 1
            if mode == "hide" and suppressed:
                continue
            host = hosts_of.get(str(p["objectid"]), "?")
            name = str(p.get("name") or "problem")
            is_ack = _int(p.get("acknowledged")) == 1 or (suppressed and mode == "ack")
            counts[LEVELS[level]] += 1
            acked += is_ack
            clock = _int(p.get("clock"))
            tags = {str(t.get("tag")): str(t.get("value") or "") for t in (p.get("tags") or [])[:8]
                    if isinstance(t, dict)}
            items.append(Item(f"problem/{p['eventid']}", f"{host}: {name}", Severity.parse(sev[LEVELS[level]]),
                              name[:80], since=float(clock) if clock else None, upstream_ack=is_ack,
                              labels={"host": host, "kind": "problem", "severity": LEVELS[level],
                                      **({"suppressed": "yes"} if suppressed else {}),
                                      **{f"tag.{k}": v for k, v in list(tags.items())[:4]}}))
        facts: dict[str, Any] = {"problems": len(items), "problems_acked": acked, "problems_truncated": truncated,
                                 **{f"problems_{k}": v for k, v in counts.items()}}
        if hosts is not None:
            if not isinstance(hosts, list):
                raise ValueError("list expected")
            down = maint = 0
            in_maint: dict[str, int] = {}
            for h in hosts:
                nm = str(h.get("name") or h["hostid"])
                if _int(h.get("maintenance_status")) == 1:
                    maint += 1
                mid = str(h.get("maintenanceid")) if _int(h.get("maintenance_status")) == 1 else ""
                mname = maints[mid][0] if maints and mid in maints else ""
                if mname:
                    in_maint[mid] = in_maint.get(mid, 0) + 1
                # interface.available and active_available (active agent checks): 0 unknown, 1 yes, 2 unavailable
                bad = sorted({IFACE_WORD.get(_int(i.get("type")), "interface") for i in (h.get("interfaces") or [])
                              if isinstance(i, dict) and _int(i.get("available")) == 2})
                if _int(h.get("active_available")) == 2 and "agent" not in bad:
                    bad.append("active agent")
                if bad:
                    down += 1
                    if down <= MAX_HOST_ITEMS:
                        items.append(Item(f"host/{h['hostid']}", nm, Severity.parse(sev["host_unavailable"]),
                                          ", ".join(bad) + " unavailable"
                                          + (f" (maintenance: {mname})" if mname else ""),
                                          upstream_ack=_int(h.get("maintenance_status")) == 1 and mode == "ack",
                                          labels={"host": nm, "kind": "host",
                                                  **({"maintenance": mname} if mname else {})}))
            facts.update({"hosts": len(hosts), "hosts_unavailable": down, "hosts_maintenance": maint})
            if in_maint and maints:
                rows = [{"name": maints[m][0], "hosts": n, "until": maints[m][1] or None} for m, n in in_maint.items()]
                facts["maintenances"] = sorted(rows, key=lambda r: (r["until"] or 0, r["name"]))[:MAX_MAINTENANCES]
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        ver = await self._rpc(ctx, "apiinfo.version", [], auth=False)
        await self._rpc(ctx, "hostgroup.get", {"output": ["groupid"], "limit": 1})  # proves the credentials
        return f"connected; Zabbix {str(ver)[:20]}"


# ---- widgets -------------------------------------------------------------------------------------------------------


def _level(item: Item) -> int:
    """Zabbix severity 0..5 of a problem item (disaster before high when both map to crit)."""
    lv = item.labels.get("severity", "")
    return LEVELS.index(lv) if lv in LEVELS else 0


class ProblemsWidget:
    """Zabbix problems: unacknowledged first, then worst (ttywall, then Zabbix severity), then oldest. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = sorted((i for i in view.items if i.key.startswith("problem/")),
                         key=lambda i: (i.upstream_ack, -int(i.severity), -_level(i), i.since or 0.0))
        if self.max:
            rows_in = rows_in[: self.max]
        if not rows_in:
            notice(canvas, view, "no problems" if view.items or view.facts else "no data")
            return
        rows = []
        for i in rows_in:
            word = "ACK" if i.upstream_ack else ("CRIT" if i.severity is Severity.CRIT else "WARN"
                                                  if i.severity is Severity.WARN else "INFO")
            fg = C_DIM if i.upstream_ack else (C_RED if i.severity is Severity.CRIT else C_YELLOW
                                               if i.severity is Severity.WARN else C_GREY)
            rows.append((Cell(word, fg, not i.upstream_ack), Cell(i.labels.get("host", "?"), C_WHITE),
                         Cell(i.detail, C_WHITE), fmt_age(view.now - i.since) if i.since else "-"))
        draw_table(canvas, (Column("SEV", 4, 10), Column("HOST", 6, 8), Column("PROBLEM", 10, 9),
                            Column("AGE", 3, 7, "r")), rows)


class HostsWidget:
    """Host availability and problem counts per Zabbix severity."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "problems" not in f:
            notice(canvas, view, "no data")
            return
        lines: list[tuple[str, str, int]] = []
        if "hosts" in f:
            bad = f["hosts_unavailable"]
            lines.append(("hosts", f"{f['hosts'] - bad}/{f['hosts']} available", C_RED if bad else C_GREEN))
            if f["hosts_maintenance"]:
                lines.append(("maintenance", f"{f['hosts_maintenance']} hosts", C_GREY))
            for m in f.get("maintenances") or []:
                left = (m["until"] or 0) - view.now
                ends = f", ends in {fmt_age(left)}" if left > 0 else ""
                lines.append(("  " + m["name"][:20], f"{m['hosts']} host{'' if m['hosts'] == 1 else 's'}{ends}", C_GREY))
        head = len(lines)
        for k, fg in (("disaster", C_RED), ("high", C_RED), ("average", C_YELLOW), ("warning", C_YELLOW),
                      ("information", C_GREY), ("not_classified", C_GREY)):
            n = f.get(f"problems_{k}", 0)
            if n:
                lines.append((k.replace("_", " "), str(n), fg))
        if len(lines) == head:
            lines.append(("problems", "none", C_GREEN))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))
        y = len(lines) + 1
        for i in sorted((i for i in view.items if i.key.startswith("host/")), key=lambda i: i.title):
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, i.title + "  " + i.detail, canvas.w, C_DIM if i.upstream_ack else C_RED)
            y += 1


ZabbixPlugin.widgets = {"problems": ProblemsWidget, "hosts": HostsWidget}

ProblemsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
HostsWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
