"""kuma plugin: Uptime Kuma monitors from its Prometheus ``/metrics`` endpoint (docs/plugins/kuma.md).

Read-only: only ``GET /metrics``. Uptime Kuma takes an API key as the Basic-auth password (empty user name).
"""

from __future__ import annotations

import base64
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._uptime as U
from ttywall.plugins._common import read_capped

SEVERITY_DEFAULTS = {"down": "crit", "pending": "info", "maintenance": "info", "cert": "warn"}
STATE_OF = {0: "down", 1: "up", 2: "pending", 3: "maintenance"}
MAX_BODY = 8 * 1024 * 1024
_LINE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+\d+)?\s*$')
_LABEL = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"\s*(?:,|$)')
_UNESC = {"n": "\n", "\\": "\\", '"': '"'}


def parse_metrics(text: str, wanted: set[str]) -> list[tuple[str, dict[str, str], float]]:
    """The samples of the metrics in ``wanted`` from Prometheus text: ``[(name, labels, value)]``."""
    out = []
    for line in text.splitlines():
        if not line or line[0] == "#":
            continue
        m = _LINE.match(line)
        if not m or m.group(1) not in wanted:
            continue
        labels: dict[str, str] = {}
        body, pos = m.group(2) or "", 0
        while pos < len(body):
            lm = _LABEL.match(body, pos)
            if not lm:
                raise ValueError("malformed label set in the metrics")
            labels[lm.group(1)] = re.sub(r"\\(.)", lambda e: _UNESC.get(e.group(1), e.group(1)), lm.group(2))
            pos = lm.end()
        try:
            out.append((m.group(1), labels, float(m.group(3))))
        except ValueError:
            raise ValueError("malformed value in the metrics") from None
    return out


class KumaPlugin(Plugin):
    api = 1
    name = "kuma"
    title = "Uptime Kuma"
    category = "monitoring"
    summary = "Monitors from an Uptime Kuma status page."
    keywords = ('uptime', 'status page')
    default_interval = 30.0
    secrets = {"api_key": "Uptime Kuma API key (Settings, API Keys); it can only read /metrics. Leave unset when "
                          "metrics authentication is disabled"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Uptime Kuma URL",
                    "description": "Base URL, e.g. https://kuma.example.com (the plugin adds /metrics)",
                    "x-ttywall": {"order": 1}},
            "cert_warn_days": {"type": "integer", "minimum": 0, "maximum": 3650, "default": 14,
                               "title": "Certificate warning",
                               "description": "Warn when a monitored certificate expires within this many days; "
                                              "0 turns it off", "x-ttywall": {"order": 2, "unit": "days"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": U.SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 3, "advanced": True}},
        },
    }

    async def _metrics(self, ctx: Context) -> str:
        headers = {"Accept": "text/plain"}
        key = ctx.secret("api_key")
        if key:
            headers["Authorization"] = "Basic " + base64.b64encode(f":{key}".encode()).decode()
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/metrics", headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Uptime Kuma rejected the API key (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Uptime Kuma answered HTTP {r.status} for /metrics")
            raw = await read_capped(r, MAX_BODY, "the metrics")
        return raw.decode("utf-8", "replace")

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        text = await self._metrics(ctx)
        samples = parse_metrics(text, {"monitor_status", "monitor_cert_days_remaining", "monitor_response_time"})
        if not any(n == "monitor_status" for n, _, _ in samples):
            raise ValueError("no monitor_status metrics in the answer (is this Uptime Kuma's /metrics?)")
        certs: dict[tuple[str, str], float] = {}
        resp: dict[tuple[str, str], float] = {}
        for n, lb, v in samples:
            ident = (lb.get("monitor_name", ""), lb.get("monitor_type", ""))
            if n == "monitor_cert_days_remaining":
                certs[ident] = v
            elif n == "monitor_response_time" and v >= 0:
                resp[ident] = v
        warn_days = int(ctx.config.get("cert_warn_days", 14))
        mons: list[dict[str, Any]] = []
        extra: list[Item] = []
        seen: dict[str, int] = {}
        for n, lb, v in samples:
            if n != "monitor_status":
                continue
            ident = (lb.get("monitor_name", ""), lb.get("monitor_type", ""))
            state = STATE_OF.get(v)  # type: ignore[call-overload]  # 1.0 == 1; NaN and others: None
            if state is None:
                raise ValueError("unexpected monitor_status value")
            name = ident[0][:80] or "?"
            seen[name] = seen.get(name, 0) + 1  # the same suffixes U.monitor_items gives the monitor items
            key = name if seen[name] == 1 else f"{name} #{seen[name]}"
            detail = (f"{resp[ident]:g} ms" if ident in resp else "") if state == "up" else state
            days = certs.get(ident)
            if (warn_days and days is not None and days == days and days <= warn_days
                    and state in ("up", "pending", "maintenance")):
                extra.append(Item(f"{key}: certificate", f"{key}: certificate", Severity.parse(sev["cert"]),
                                  f"expires in {int(days)} d" if days >= 0 else "expired", labels={"kind": "kuma"}))
            mons.append({"name": name, "state": state, "detail": detail})
        items, facts = U.monitor_items("kuma", mons, sev, 0)
        return Snapshot(items=tuple(items) + tuple(extra), facts=facts)

    async def test(self, ctx: Context) -> str:
        text = await self._metrics(ctx)
        n = sum(1 for s in parse_metrics(text, {"monitor_status"}))
        if not n:
            raise ValueError("no monitor_status metrics in the answer (is this Uptime Kuma's /metrics?)")
        return f"connected; {n} monitor{'s' if n != 1 else ''}"


KumaPlugin.widgets = U.widgets()
