"""alerts plugin: firing alerts of Alertmanager, Prometheus or VictoriaMetrics (vmalert) (docs/plugins/alerts.md).

Polling only. Read-only: ``GET /api/v2/alerts`` (Alertmanager) or ``GET /api/v1/alerts`` (Prometheus, vmalert).
A silenced or inhibited Alertmanager alert is shown as acknowledged (``upstream_ack``).
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice, read_capped)

SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"critical": "crit", "warning": "warn", "info": "info", "none": "info", "other": "warn"}
FLAVORS = ["alertmanager", "prometheus", "vmalert"]
MAX_BODY = 8 * 1024 * 1024


def _ts(value: Any) -> float | None:
    """RFC 3339 with optional fractional seconds of any length (Go prints nanoseconds)."""
    if not isinstance(value, str) or not value or value.startswith("0001-"):
        return None
    s = value.strip().replace("Z", "+00:00")
    if "." in s:
        head, rest = s.split(".", 1)
        digits = ""
        while rest and rest[0].isdigit():
            digits, rest = digits + rest[0], rest[1:]
        s = f"{head}.{digits[:6]}{rest}"
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _where(labels: Mapping[str, str]) -> str:
    """The object an alert is about: the first of the usual labels."""
    for k in ("instance", "pod", "node", "nodename", "device", "service", "job", "namespace"):
        if labels.get(k):
            return str(labels[k])
    return ""


class AlertsPlugin(Plugin):
    api = 1
    name = "alerts"
    title = "Alerts (Prometheus / Alertmanager)"
    category = "monitoring"
    summary = "Firing alerts from Prometheus or Alertmanager."
    keywords = ('prometheus', 'alertmanager', 'alerting')
    default_interval = 30.0
    secrets = {"token": "Bearer token, when the endpoint needs one (optional)",
               "password": "Password for basic authentication, when a username is set (optional)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "URL",
                    "description": "Base URL of Alertmanager, Prometheus or vmalert, e.g. http://alertmanager.example.net:9093",
                    "x-ttywall": {"order": 1}},
            "flavor": {"enum": FLAVORS, "default": "alertmanager", "title": "Kind",
                       "description": "alertmanager reads /api/v2/alerts and honours silences and inhibitions; "
                                      "prometheus and vmalert read /api/v1/alerts (alerting rules)",
                       "x-ttywall": {"order": 2}},
            "username": {"type": "string", "title": "Username",
                         "description": "For basic authentication (the password is the secret)", "x-ttywall": {"order": 3}},
            "severity_label": {"type": "string", "default": "severity", "title": "Severity label",
                               "description": "The alert label that carries the severity",
                               "x-ttywall": {"order": 4}},
            "ignore_alerts": {"type": "array", "items": {"type": "string"}, "default": ["Watchdog", "InfoInhibitor"],
                              "title": "Ignored alert names",
                              "description": "One per line, * globs allowed. These never show as problems",
                              "x-ttywall": {"order": 5}},
            "match": {"type": "array", "items": {"type": "string"}, "title": "Only alerts with labels",
                      "description": "One per line, 'label=value' with * globs (namespace=prod*). All must match; "
                                     "empty means every alert", "x-ttywall": {"order": 6}},
            "group_by": {"type": "array", "items": {"type": "string"}, "title": "Group by labels",
                         "description": "Label names, one per line (alertname, namespace). Alerts with the same "
                                        "values become one problem with a count; empty shows each alert",
                         "x-ttywall": {"order": 7}},
            "include_pending": {"type": "boolean", "default": False, "title": "Show pending alerts",
                                "description": "Prometheus/vmalert alerts that wait for their 'for:' time, as info",
                                "x-ttywall": {"order": 8, "advanced": True}},
            "watchdog": {"type": "boolean", "default": False, "title": "Watch the alert pipeline",
                         "description": "Warn when the always-firing Watchdog alert is absent: alerts may not be "
                                        "evaluated or delivered", "x-ttywall": {"order": 9, "advanced": True}},
            "watchdog_name": {"type": "string", "default": "Watchdog", "title": "Watchdog alert name",
                              "x-ttywall": {"order": 10, "advanced": True}},
            "watchdog_missing_after": {"type": "integer", "minimum": 60, "default": 600, "title": "Watchdog missing after",
                                       "description": "Seconds without the Watchdog alert before it is a problem",
                                       "x-ttywall": {"order": 11, "unit": "s", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each value of the severity label means here ('other' = any other value "
                                        "or no label)",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 12, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._wd_seen: float | None = None  # when the Watchdog was last seen (or when polling began)

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> Any:
        base = str(ctx.config["url"]).rstrip("/")
        headers = {"Accept": "application/json"}
        token = ctx.secret("token")
        auth = None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif ctx.config.get("username"):
            import aiohttp

            auth = aiohttp.BasicAuth(str(ctx.config["username"]), ctx.secret("password", required=True) or "")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers, auth=auth) as r:
            if r.status in (401, 403):
                raise AuthError(f"the alert endpoint rejected the credentials (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"the alert endpoint answered HTTP {r.status} for {path}")
            raw = await read_capped(r, MAX_BODY, "the alert answer")

        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"the alert endpoint answered non-JSON for {path}") from None

    async def _fetch(self, ctx: Context) -> list[dict[str, Any]]:
        """Alerts as dicts: labels, annotations, since, acked, pending."""
        flavor = ctx.config.get("flavor", "alertmanager")
        out: list[dict[str, Any]] = []
        try:
            if flavor == "alertmanager":
                body = await self._get(ctx, "/api/v2/alerts", {"active": "true", "silenced": "true",
                                                              "inhibited": "true", "unprocessed": "true"})
                if not isinstance(body, list):
                    raise ValueError("list expected")
                for a in body:
                    st = a.get("status") or {}
                    out.append({"labels": {str(k): str(v) for k, v in (a.get("labels") or {}).items()},
                                "annotations": {str(k): str(v) for k, v in (a.get("annotations") or {}).items()},
                                "since": _ts(a.get("startsAt")), "pending": False,
                                "acked": bool(st.get("silencedBy") or st.get("inhibitedBy")),
                                "fp": str(a.get("fingerprint") or "")})
            else:
                body = await self._get(ctx, "/api/v1/alerts")
                if not isinstance(body, dict) or body.get("status") != "success":
                    raise ValueError("unexpected answer (status is not success)")
                rows = body["data"]["alerts"]
                if not isinstance(rows, list):
                    raise ValueError("list expected")
                for a in rows:
                    state = str(a.get("state", "firing"))
                    if state not in ("firing", "pending"):
                        continue
                    out.append({"labels": {str(k): str(v) for k, v in (a.get("labels") or {}).items()},
                                "annotations": {str(k): str(v) for k, v in (a.get("annotations") or {}).items()},
                                "since": _ts(a.get("activeAt")), "pending": state == "pending", "acked": False,
                                "fp": ""})
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"unexpected answer from the alert endpoint ({type(e).__name__})") from None
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        alerts = await self._fetch(ctx)
        return self._build(ctx, alerts, self._now())

    def _build(self, ctx: Context, alerts: list[dict[str, Any]], now: float) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        label = str(cfg.get("severity_label") or "severity")
        ignore = [str(g) for g in (cfg.get("ignore_alerts", ["Watchdog", "InfoInhibitor"]) or [])]
        wd_name = str(cfg.get("watchdog_name") or "Watchdog")
        only = []
        for m in cfg.get("match") or []:
            k, _, v = str(m).partition("=")
            only.append((k.strip(), v.strip() or "*"))
        group_by = [str(g) for g in (cfg.get("group_by") or [])]
        wd_seen = any(a["labels"].get("alertname") == wd_name for a in alerts)
        kept = []
        pending = 0
        for a in alerts:
            name = a["labels"].get("alertname", "")
            if any(fnmatch.fnmatchcase(name, g) for g in ignore) or name == wd_name and cfg.get("watchdog"):
                continue
            if any(not fnmatch.fnmatchcase(a["labels"].get(k, ""), v) for k, v in only):
                continue
            if a["pending"]:
                pending += 1
                if not cfg.get("include_pending"):
                    continue
            kept.append(a)

        def level(a: Mapping[str, Any]) -> Severity:
            if a["pending"]:
                return Severity.INFO
            raw = a["labels"].get(label, "").lower()
            return Severity.parse(sev[raw] if raw in SEVERITY_DEFAULTS and raw != "other" else sev["other"])

        items: list[Item] = []
        if group_by:
            groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
            for a in kept:
                groups.setdefault(tuple(a["labels"].get(g, "") for g in group_by), []).append(a)
            for vals, members in groups.items():
                loud = [a for a in members if not a["acked"]]
                # the group's severity is that of its unacknowledged members: a silenced critical alert must not
                # make a group with one open warning flash as critical
                worst = max(level(a) for a in (loud or members))
                first = min(members, key=lambda a: (a["since"] is None, a["since"] or 0))
                name = "/".join(v for v in vals if v) or "alerts"
                n = len(members)
                items.append(Item("group/" + "/".join(vals), name + (f" ({n})" if n > 1 else ""), worst,
                                  (first["annotations"].get("summary") or _where(first["labels"]))[:80],
                                  since=first["since"], upstream_ack=not loud,
                                  labels={"kind": "alert", "count": str(n),
                                          **{g: v for g, v in zip(group_by, vals) if v}}))
        else:
            for a in kept:
                lab = a["labels"]
                ident = a["fp"] or hashlib.sha1(repr(sorted(lab.items())).encode()).hexdigest()[:12]
                name = lab.get("alertname", "alert")
                where = _where(lab)
                ann = a["annotations"]
                items.append(Item(f"alert/{name}/{ident}", f"{name} @ {where}" if where else name, level(a),
                                  (ann.get("summary") or ann.get("description") or ann.get("message") or "")[:80],
                                  since=a["since"], upstream_ack=a["acked"],
                                  labels={"kind": "alert", **{k: v for k, v in lab.items()
                                                              if k in ("alertname", "namespace", "instance", "job")}}))
        firing = [a for a in kept if not a["pending"]]
        facts: dict[str, Any] = {
            "alerts": len(firing), "alerts_crit": sum(level(a) is Severity.CRIT and not a["acked"] for a in firing),
            "alerts_warn": sum(level(a) is Severity.WARN and not a["acked"] for a in firing),
            "alerts_acked": sum(bool(a["acked"]) for a in firing),
            "alerts_pending": pending}
        if cfg.get("watchdog"):
            if wd_seen or self._wd_seen is None:
                self._wd_seen = now
            missing = now - (self._wd_seen or now)
            lost = missing > float(cfg.get("watchdog_missing_after", 600))
            facts["watchdog_ok"] = not lost
            items.append(Item("pipeline", "alert pipeline", Severity.WARN if lost else Severity.OK,
                              f"no {wd_name} alert for {fmt_age(missing)}" if lost else "watchdog firing",
                              since=(self._wd_seen or now) if lost else None, labels={"kind": "pipeline"}))
        items.append(Item("status", "alerts", Severity.OK, f"{len(firing)} firing", labels={"kind": "status"}))
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        alerts = await self._fetch(ctx)
        return f"connected; {ctx.config.get('flavor', 'alertmanager')}, {len(alerts)} alerts"


# ---- widgets -------------------------------------------------------------------------------------------------------


class SummaryWidget:
    """Counts of firing alerts by severity, acknowledged (silenced) and pipeline state."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "alerts" not in f:
            notice(canvas, view, "no data")
            return
        lines = [("alerts", "none firing" if not f["alerts"] else
                  f"{f['alerts_crit']} critical  {f['alerts_warn']} warning",
                  C_GREEN if not f["alerts"] else (C_RED if f["alerts_crit"] else C_YELLOW)),
                 ("silenced", f"{f['alerts_acked']} silenced or inhibited", C_DIM if f["alerts_acked"] else C_GREY)]
        if f.get("alerts_pending"):
            lines.append(("pending", str(f["alerts_pending"]), C_GREY))
        if "watchdog_ok" in f:
            lines.append(("pipeline", "watchdog firing" if f["watchdog_ok"] else "WATCHDOG MISSING",
                          C_GREEN if f["watchdog_ok"] else C_YELLOW))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))


class AlertsWidget:
    """Firing alerts, unacknowledged and worst first. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        alerts = sorted((i for i in view.items if i.labels.get("kind") == "alert"),
                        key=lambda i: (i.upstream_ack, -int(i.severity), i.title))
        if self.max:
            alerts = alerts[: self.max]
        if not alerts:
            notice(canvas, view, "no alerts firing" if view.items else "no data")
            return
        rows = []
        for i in alerts:
            word = "SIL" if i.upstream_ack else {Severity.CRIT: "CRIT", Severity.WARN: "WARN"}.get(i.severity, "INFO")
            fg = C_DIM if i.upstream_ack else (C_RED if i.severity is Severity.CRIT else
                                               C_YELLOW if i.severity is Severity.WARN else C_GREY)
            rows.append((Cell(word, fg, not i.upstream_ack), Cell(i.title, C_WHITE),
                         fmt_age(view.now - i.since) if i.since else "-", Cell(i.detail, C_GREY)))
        draw_table(canvas, (Column("SEV", 4, 10), Column("ALERT", 10, 9, "l", 44), Column("AGE", 3, 7, "r"),
                            Column("SUMMARY", 10, 3)), rows)


AlertsPlugin.widgets = {"summary": SummaryWidget, "alerts": AlertsWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
AlertsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
