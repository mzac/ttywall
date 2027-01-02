"""checkmk plugin: host and service problems from the Checkmk REST API (docs/plugins/checkmk.md).

Two ``GET`` requests per poll: the monitored hosts (``/domain-types/host/collections/all``) and the services that are
not OK (``/domain-types/service/collections/all`` with a livestatus query filter). The label, folder and host group
filters are part of that query, and are checked again here on the answer. Read-only: nothing is acknowledged,
scheduled or changed in Checkmk.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView
from ttywall.plugin_api import TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice, read_capped)

SEVERITY_DEFAULTS = {"host_down": "crit", "host_unreachable": "warn", "service_critical": "crit",
                     "service_warning": "warn", "service_unknown": "warn", "soft": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_BODY = 32 * 1024 * 1024
HOST_COLUMNS = ["name", "state", "state_type", "last_state_change", "acknowledged", "scheduled_downtime_depth",
                "plugin_output"]
SERVICE_COLUMNS = ["host_name", "description", "state", "state_type", "last_state_change", "acknowledged",
                   "scheduled_downtime_depth", "host_scheduled_downtime_depth", "plugin_output"]
NOT_OK = {"op": "!=", "left": "state", "right": "0"}
PUSH_RETRY = 3600.0  # seconds the filters stay out of the query after Checkmk refused one
SERVICE_WORDS = {1: "WARNING", 2: "CRITICAL", 3: "UNKNOWN"}
HOST_WORDS = {0: "UP", 1: "DOWN", 2: "UNREACHABLE"}


def _oneline(text: Any, n: int = 90) -> str:
    return " ".join(str(text or "").split())[:n]


def _int(v: Any) -> int:
    return int(v) if v not in (None, "") else 0


def _label_set(raw: Any) -> set[str]:
    """Checkmk labels (a mapping key -> value from the REST API) as ``key:value`` strings."""
    if isinstance(raw, dict):
        return {f"{k}:{v}" for k, v in raw.items()}
    if isinstance(raw, list):  # older answers: a list of [key, value] pairs
        return {f"{p[0]}:{p[1]}" for p in raw if isinstance(p, (list, tuple)) and len(p) == 2}
    return set()


def _folder(filename: Any) -> str:
    """The Setup folder of a host from its livestatus ``filename`` (``/wato/servers/linux/hosts.mk``)."""
    parts = [p for p in str(filename or "").split("/") if p]
    if parts and parts[0] == "wato":
        parts = parts[1:]
    return "/".join(parts[:-1]) if parts and parts[-1].endswith(".mk") else "/".join(parts)


def _norm_folder(f: str) -> str:
    return "/".join(p for p in str(f).split("/") if p)


def _in_folders(folder: str, folders: list[str]) -> bool:
    return any(f == "" or folder == f or folder.startswith(f + "/") for f in folders)


def _leaf(left: str, op: str, right: str) -> dict[str, Any]:
    return {"op": op, "left": left, "right": right}


def _all(parts: list[dict[str, Any]]) -> dict[str, Any] | None:
    return {"op": "and", "expr": parts} if len(parts) > 1 else parts[0] if parts else None


def _any(parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"op": "or", "expr": parts} if len(parts) > 1 else parts[0]


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _label_filter(column: str, label: str) -> dict[str, Any]:
    """``key:value`` as a filter on a livestatus dictionary column: ``labels = 'key' 'value'``."""
    key, _, value = label.partition(":")
    return _leaf(column, "=", f"{_quoted(key)} {_quoted(value)}")


def _folder_filter(column: str, folder: str) -> dict[str, Any]:
    """A regular expression over the ``filename`` that takes in at least what ``_folder`` puts in ``folder``."""
    escaped = re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", folder)
    return _leaf(column, "~", f"^/*(wato/)?{escaped}(/|$)")


def filter_query(prefix: str, host_labels: list[str], folders: list[str], groups: list[str],
                 service_labels: list[str]) -> list[dict[str, Any]]:
    """The filters as livestatus query parts (all must hold), for hosts (``prefix`` "") or services ("host_"). They
    only need to let through everything the check in ``poll`` would keep; a value that cannot be written in a query
    is left to that check."""
    def usable(values: list[str]) -> bool:
        return not any("\n" in v or "\r" in v for v in values)

    parts = [_label_filter(prefix + "labels", x) for x in host_labels if usable([x])]
    if folders and "" not in folders and usable(folders):  # "" is the root: every host
        parts.append(_any([_folder_filter(prefix + "filename", f) for f in folders]))
    if groups and usable(groups):
        parts.append(_any([_leaf(prefix + "groups", ">=", g) for g in groups]))  # >= on a list: contains
    parts += [_label_filter("labels", x) for x in service_labels if usable([x])]
    return parts


class _Refused(ConnectionError):
    """Checkmk did not take the request (HTTP 400 or 500): perhaps a filter it cannot read."""


class CheckmkPlugin(Plugin):
    api = 1
    name = "checkmk"
    title = "Checkmk"
    category = "monitoring"
    summary = "Host and service problems from Checkmk."
    keywords = ("check_mk", "nagios", "hosts", "services", "livestatus")
    default_interval = 30.0
    secrets = {"automation_secret": "Automation secret of the Checkmk automation user (read-only role, see the docs page)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url", "site", "username"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Checkmk URL",
                    "description": "https://checkmk.example.com (without the site name)",
                    "x-ttywall": {"order": 1, "group": "Connection"}},
            "site": {"type": "string", "pattern": "^[A-Za-z0-9_-]+$", "title": "Site",
                     "description": "Name of the Checkmk site (the first part of the path in the web interface)",
                     "x-ttywall": {"order": 2, "group": "Connection"}},
            "username": {"type": "string", "title": "Automation user",
                         "description": "ID of the automation user (the secret is a secret option)",
                         "x-ttywall": {"order": 3, "group": "Connection"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each state means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 7, "group": "Problems", "advanced": True}},
            "hide_down_host_services": {"type": "boolean", "default": True, "title": "Hide services of down hosts",
                                        "description": "No items for the services of a host that is down or unreachable "
                                                       "(hard state): the host item says it",
                                        "x-ttywall": {"order": 8, "group": "Problems"}},
            "host_labels": {"type": "array", "items": {"type": "string", "pattern": "^[^:]+:.*$"}, "default": [],
                            "title": "Host labels",
                            "description": "Only hosts with all of these labels (key:value), and their services",
                            "x-ttywall": {"order": 4, "group": "Filters"}},
            "service_labels": {"type": "array", "items": {"type": "string", "pattern": "^[^:]+:.*$"}, "default": [],
                               "title": "Service labels",
                               "description": "Only services with all of these labels (key:value); hosts are not filtered by it",
                               "x-ttywall": {"order": 5, "group": "Filters"}},
            "folders": {"type": "array", "items": {"type": "string"}, "default": [], "title": "Folders",
                        "description": "Only hosts in one of these Setup folders or below (servers/linux; / = all), and their services",
                        "x-ttywall": {"order": 6, "group": "Filters"}},
            "host_groups": {"type": "array", "items": {"type": "string"}, "default": [], "title": "Host groups",
                            "description": "Only hosts in at least one of these host groups (the name, not the alias), "
                                           "and their services",
                            "x-ttywall": {"order": 9, "group": "Filters"}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._push_after = 0.0  # when the filters go into the query again

    async def _get(self, ctx: Context, path: str, params: list[tuple[str, str]] | None = None) -> Any:
        base = f"{str(ctx.config['url']).rstrip('/')}/{quote(str(ctx.config['site']), safe='')}/check_mk/api/1.0"
        secret = ctx.secret("automation_secret", required=True) or ""
        headers = {"Authorization": f"Bearer {ctx.config['username']} {secret}", "Accept": "application/json"}
        async with ctx.http().get(base + path, params=params, headers=headers) as r:
            if r.status == 401:
                raise AuthError("Checkmk rejected the automation user or secret (HTTP 401)")
            if r.status == 403:
                raise AuthError("the Checkmk automation user may not read this (HTTP 403): check its role")
            if r.status in (400, 500):
                raise _Refused(f"Checkmk answered HTTP {r.status} for {path}")
            if r.status != 200:
                raise ConnectionError(f"Checkmk answered HTTP {r.status} for {path}")
            raw = await read_capped(r, MAX_BODY, "the Checkmk answer")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"Checkmk answered non-JSON for {path}") from None

    async def _rows(self, ctx: Context, path: str, columns: list[str], query: str | None) -> list[Mapping[str, Any]]:
        params = [("columns", c) for c in columns] + ([("query", query)] if query else [])
        body = await self._get(ctx, path, params)
        rows = body.get("value") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ValueError(f"unexpected answer from Checkmk for {path}")
        out = []
        for row in rows:
            ext = row.get("extensions") if isinstance(row, dict) else None
            if not isinstance(ext, dict):
                raise ValueError(f"unexpected answer from Checkmk for {path}")
            out.append(ext)
        return out

    async def _filtered(self, ctx: Context, path: str, columns: list[str], base: list[dict[str, Any]],
                        filters: list[dict[str, Any]]) -> list[Mapping[str, Any]]:
        """The rows, with the filters in the query unless Checkmk refused one lately: then it sends everything and
        the check in ``poll`` does all the filtering."""
        async def ask(parts: list[dict[str, Any]]) -> list[Mapping[str, Any]]:
            query = _all(parts)
            return await self._rows(ctx, path, columns,
                                    json.dumps(query, separators=(",", ":")) if query else None)

        if not filters or self._now() < self._push_after:
            return await ask(base)
        try:
            return await ask(base + filters)
        except _Refused:
            rows = await ask(base)  # fails too: not the filters' fault
            self._push_after = self._now() + PUSH_RETRY
            return rows

    async def poll(self, ctx: Context) -> Snapshot:
        # Filters go into the livestatus query and are applied again here, on extra columns read only when a filter
        # is set.
        host_labels = set(ctx.config.get("host_labels") or ())
        service_labels = set(ctx.config.get("service_labels") or ())
        folders = [_norm_folder(f) for f in ctx.config.get("folders") or ()]
        groups = [str(g) for g in ctx.config.get("host_groups") or ()]
        hcols, scols = list(HOST_COLUMNS), list(SERVICE_COLUMNS)
        if host_labels:
            hcols.append("labels")
            scols.append("host_labels")
        if folders:
            hcols.append("filename")
            scols.append("host_filename")
        if groups:
            hcols.append("groups")
            scols.append("host_groups")
        if service_labels:
            scols.append("labels")
        hosts = await self._filtered(ctx, "/domain-types/host/collections/all", hcols, [],
                                     filter_query("", sorted(host_labels), folders, groups, []))
        services = await self._filtered(ctx, "/domain-types/service/collections/all", scols, [NOT_OK],
                                        filter_query("host_", sorted(host_labels), folders, groups,
                                                     sorted(service_labels)))
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        items: list[Item] = []
        facts = {"hosts_up": 0, "hosts_down": 0, "hosts_unreachable": 0, "services_warning": 0,
                 "services_critical": 0, "services_unknown": 0, "soft": 0, "acked": 0,
                 "problems_hosts": 0, "problems_services": 0}

        def wanted(row: Mapping[str, Any], prefix: str) -> bool:
            if host_labels and not host_labels <= _label_set(row.get(prefix + "labels")):
                return False
            if groups and not set(groups) & set(row.get(prefix + "groups") or ()):
                return False
            return not folders or _in_folders(_folder(row.get(prefix + "filename")), folders)

        hide_down = bool(ctx.config.get("hide_down_host_services", True))
        down_hosts: set[str] = set()
        try:
            for h in hosts:
                if not wanted(h, ""):
                    continue
                state, hard = _int(h["state"]), _int(h.get("state_type", 1)) == 1
                if state == 0:
                    facts["hosts_up"] += 1
                    continue
                name = str(h["name"])
                if hard and hide_down:
                    down_hosts.add(name)
                self._add(items, facts, sev, f"host/{name}", name, state, hard, h, host=name, service=None)
            for s in services:
                if not wanted(s, "host_") or (service_labels and not service_labels <= _label_set(s.get("labels"))):
                    continue
                state, hard = _int(s["state"]), _int(s.get("state_type", 1)) == 1
                if state == 0:
                    continue
                host, desc = str(s["host_name"]), str(s["description"])
                if host in down_hosts:
                    continue  # the host problem says it all; its services only repeat it
                self._add(items, facts, sev, f"service/{host}!{desc}", f"{host} / {desc}", state, hard, s,
                          host=host, service=desc)
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Checkmk ({type(e).__name__})") from None
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _add(items: list[Item], facts: dict[str, int], sev: Mapping[str, str], key: str, title: str, state: int,
             hard: bool, row: Mapping[str, Any], host: str, service: str | None) -> None:
        if service is None:
            word, level = HOST_WORDS.get(state, "?"), sev["host_down" if state == 1 else "host_unreachable"]
        else:
            word = SERVICE_WORDS.get(state, "UNKNOWN")
            level = sev[{1: "service_warning", 2: "service_critical"}.get(state, "service_unknown")]
        downtime = _int(row.get("scheduled_downtime_depth")) > 0 or _int(row.get("host_scheduled_downtime_depth")) > 0
        acked = _int(row.get("acknowledged")) > 0 or downtime
        if not hard:
            level = sev["soft"]
            facts["soft"] += 1
        else:
            if service is None:
                facts["hosts_down" if state == 1 else "hosts_unreachable"] += 1
                facts["problems_hosts"] += 1
            else:
                facts["services_" + word.lower()] += 1
                facts["problems_services"] += 1
            facts["acked"] += 1 if acked else 0
        detail = ("soft " if not hard else "") + (_oneline(row.get("plugin_output")) or word)
        labels = {"host": host, "kind": "host" if service is None else "service"}
        if service:
            labels["service"] = service
        since = _int(row.get("last_state_change")) or None
        items.append(Item(key, title, Severity.parse(level), detail, since=since, upstream_ack=acked, labels=labels))

    async def test(self, ctx: Context) -> str:
        body = await self._get(ctx, "/version")
        try:
            return f"connected; Checkmk {body['versions']['checkmk']}, site {ctx.config['site']}"
        except (KeyError, TypeError):
            raise ValueError("unexpected answer from Checkmk for /version") from None


# ---- widgets -------------------------------------------------------------------------------------------------------


class SummaryWidget:
    """Hosts up/down, services by state (problems only), open problems. Only hard states count."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "hosts_up" not in f:
            notice(canvas, view, "no data")
            return
        down = f["hosts_down"] + f["hosts_unreachable"]
        crit = sum(1 for i in view.problems if i.severity is Severity.CRIT and not i.upstream_ack)
        svc = f["services_warning"] + f["services_critical"] + f["services_unknown"]
        lines = [
            ("hosts", f"{f['hosts_up']} up  {f['hosts_down']} down" + (f"  {f['hosts_unreachable']} unreach" if f["hosts_unreachable"] else ""),
             C_RED if f["hosts_down"] else C_YELLOW if down else C_GREEN),
            ("services", f"{f['services_warning']} warn  {f['services_critical']} crit  {f['services_unknown']} unkn" if svc else "no problems",
             C_RED if f["services_critical"] else C_YELLOW if svc else C_GREEN),
            ("problems", (f"{len(view.problems)}" + (f"  ({crit} critical, unacknowledged)" if crit else "")
                          + (f"  ({f['acked']} acknowledged)" if f.get("acked") else "")) if view.problems else "none",
             C_RED if crit else C_YELLOW if view.problems else C_GREEN),
        ]
        if f.get("soft"):
            lines.append(("soft", f"{f['soft']} retrying (not counted)", C_DIM))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))


class AlertsWidget:
    """Hosts and services that are not OK, unacknowledged first, with age. Options: ``max``, ``soft``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.soft = bool(o.get("soft", False))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = sorted((i for i in view.items if self.soft or i.severity >= Severity.WARN),
                         key=lambda i: (i.upstream_ack, -int(i.severity), i.title))
        if self.max:
            rows_in = rows_in[: self.max]
        if not rows_in:
            notice(canvas, view, "all OK" if "hosts_up" in view.facts else "no data")
            return
        rows = []
        for i in rows_in:
            word = "ACK" if i.upstream_ack else {Severity.CRIT: "CRIT", Severity.WARN: "WARN"}.get(i.severity, "SOFT")
            fg = C_DIM if i.upstream_ack else {Severity.CRIT: C_RED, Severity.WARN: C_YELLOW}.get(i.severity, C_GREY)
            rows.append((Cell(word, fg, not i.upstream_ack), Cell(i.title, C_WHITE),
                         fmt_age(view.now - i.since) if i.since else "-", Cell(i.detail, C_GREY)))
        draw_table(canvas, (Column("SEV", 4, 10), Column("OBJECT", 8, 9, max_width=36), Column("AGE", 3, 7, "r"),
                            Column("OUTPUT", 10, 3)), rows)


CheckmkPlugin.widgets = {"summary": SummaryWidget, "alerts": AlertsWidget, "problems": ProblemsWidget}

SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
AlertsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
