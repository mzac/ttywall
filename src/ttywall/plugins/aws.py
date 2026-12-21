"""aws plugin: CloudWatch alarms and AWS Health events (docs/plugins/aws.md).

Polling only. Read-only: CloudWatch is asked with ``GET ?Action=DescribeAlarms`` (the Query API). AWS Health only
has a JSON-RPC style API where every call is a ``POST``; the plugin sends ``POST`` only with the target in
``ALLOWED_TARGETS`` (``DescribeEvents``). Requests are signed with SigV4 (``_sigv4``, standard library); the
credentials are secrets and never leave the process except as the signature.
"""

from __future__ import annotations

import fnmatch
import json
import time
from typing import Any, Callable, Mapping
from xml.etree import ElementTree

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView
from ttywall.plugin_api import SizeHints, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, draw_table, fmt_age,
                                     notice, parse_iso, read_capped)
from ttywall.plugins._sigv4 import sign, signed_url

# The only Health calls this plugin ever sends (POST is how the API is defined; these only read).
ALLOWED_TARGETS = frozenset({"AWSHealth_20160804.DescribeEvents"})
MAX_BODY = 8 * 1024 * 1024
PAGE = 100
MAX_ALARMS = 500
MAX_EVENTS = 200
MAX_PAGES = 10
HEALTH_STATES = ("issue", "investigation", "scheduledChange", "accountNotification")
HEALTH_DEFAULTS = {"issue": "warn", "investigation": "warn", "scheduledChange": "info", "accountNotification": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
AUTH_CODES = frozenset({"invalidclienttokenid", "signaturedoesnotmatch", "expiredtoken", "unrecognizedclientexception",
                        "accessdenied", "accessdeniedexception", "missingauthenticationtoken", "invalidsignature",
                        "incompletesignature", "authfailure", "invalidaccesskeyid", "requestexpired"})


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _kids(el: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [c for c in el if _local(c.tag) == name]


def _text(el: ElementTree.Element, name: str) -> str:
    for c in el:
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def parse_rules(lines: Any) -> list[tuple[str, Severity]]:
    """'name-glob=severity' per line -> [(lower-case glob, Severity)], first match wins."""
    out: list[tuple[str, Severity]] = []
    for raw in lines or []:
        s = str(raw).strip()
        if not s:
            continue
        pat, sep, sev = s.rpartition("=")
        if not sep or not pat.strip() or sev.strip().lower() not in SEV_CHOICES:
            raise ValueError(f"alarm_severity line {s!r}: expected 'name-glob=ok|info|warn|crit'")
        out.append((pat.strip().lower(), Severity.parse(sev.strip().lower())))
    return out


class AwsPlugin(Plugin):
    api = 1
    name = "aws"
    title = "AWS"
    category = "cloud"
    summary = "CloudWatch alarms and AWS Health events."
    keywords = ("cloudwatch", "amazon", "health", "alarms")
    default_interval = 60.0
    secrets = {"access_key_id": "Access key ID of an IAM user or role with the read-only policy of docs/plugins/aws.md",
               "secret_access_key": "Secret access key belonging to the access key ID",
               "session_token": "Session token, only for temporary credentials (STS)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["region"],
        "properties": {
            "region": {"type": "string", "pattern": "^[a-z0-9-]{3,30}$", "title": "Region",
                       "description": "Region whose CloudWatch alarms are read, e.g. eu-west-1",
                       "x-ttywall": {"order": 1}},
            "alarms": {"type": "boolean", "default": True, "title": "CloudWatch alarms",
                       "description": "Read alarms in ALARM state (and optionally INSUFFICIENT_DATA)",
                       "x-ttywall": {"order": 2}},
            "alarm_severity": {"type": "array", "items": {"type": "string"}, "title": "Alarm severity by name",
                               "description": "One per line: 'name-glob=severity', first match wins (e.g. "
                                              "prod-*=crit, *-lowprio=warn). Others use the default below",
                               "x-ttywall": {"order": 3}},
            "alarm_default": {"enum": SEV_CHOICES, "default": "crit", "title": "Default alarm severity",
                              "description": "Severity of an alarm in ALARM state no line above matches",
                              "x-ttywall": {"order": 4}},
            "insufficient_data": {"enum": ["off", "unknown", "info", "warn"], "default": "off",
                                  "title": "INSUFFICIENT_DATA alarms",
                                  "description": "off = not shown; otherwise the severity they get",
                                  "x-ttywall": {"order": 5}},
            "name_prefix": {"type": "string", "title": "Alarm name prefix",
                            "description": "Only alarms whose name starts with this",
                            "x-ttywall": {"order": 6, "advanced": True}},
            "health": {"type": "boolean", "default": False, "title": "AWS Health events",
                       "description": "Open and upcoming events of this account (needs a Business, Enterprise On-Ramp "
                                      "or Enterprise support plan: AWS answers SubscriptionRequiredException otherwise)",
                       "x-ttywall": {"order": 7}},
            "health_regions": {"type": "array", "items": {"type": "string"}, "title": "Health regions",
                               "description": "Only events of these regions (use 'global' for global events); "
                                              "empty = all", "x-ttywall": {"order": 8, "advanced": True}},
            "health_severity": {"type": "object", "additionalProperties": False, "title": "Health severity",
                                "description": "What each AWS Health event category means here",
                                "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                               for k, d in HEALTH_DEFAULTS.items()},
                                "x-ttywall": {"order": 9, "advanced": True}},
            "health_region": {"type": "string", "pattern": "^[a-z0-9-]{3,30}$", "default": "us-east-1",
                              "title": "Health endpoint region",
                              "description": "us-east-1 (default) or us-east-2: where the global Health endpoint lives",
                              "x-ttywall": {"order": 10, "advanced": True}},
            "endpoint": {"type": "string", "format": "uri", "title": "CloudWatch endpoint",
                         "description": "Overrides https://monitoring.<region>.amazonaws.com (VPC endpoint, "
                                        "compatible server)", "x-ttywall": {"order": 11, "advanced": True}},
            "health_endpoint": {"type": "string", "format": "uri", "title": "Health endpoint",
                                "description": "Overrides https://health.<health region>.amazonaws.com",
                                "x-ttywall": {"order": 12, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        try:
            parse_rules(options.get("alarm_severity"))
        except ValueError:
            return ["alarm_severity"], "bad-entry"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    # -- signed requests ------------------------------------------------------------------------------------

    def _creds(self, ctx: Context) -> tuple[str, str, str | None]:
        return (str(ctx.secret("access_key_id", required=True)), str(ctx.secret("secret_access_key", required=True)),
                ctx.secret("session_token") or None)

    async def _send(self, ctx: Context, method: str, url: str, query: Mapping[str, str], body: bytes,
                    headers: Mapping[str, str], region: str, service: str, what: str) -> tuple[int, bytes]:
        key, secret, token = self._creds(ctx)
        hdr = sign(method, url, query, body, region=region, service=service, access_key=key, secret_key=secret,
                   session_token=token, headers=headers)
        full = signed_url(url, query)
        async with ctx.http().request(method, full, data=body or None, headers=hdr) as r:
            raw = await read_capped(r, MAX_BODY, f"the AWS answer to {what}")
            return r.status, raw

    @staticmethod
    def _fail(status: int, code: str, message: str, what: str) -> Exception:
        if status in (401, 403) or code.lower() in AUTH_CODES:
            return AuthError(f"AWS rejected the credentials for {what}: {code or status}")
        return ConnectionError(f"AWS answered HTTP {status} for {what}: {code} {message[:100]}".strip())

    # -- CloudWatch ------------------------------------------------------------------------------------------

    def _cw_url(self, ctx: Context) -> str:
        return str(ctx.config.get("endpoint") or f"https://monitoring.{ctx.config['region']}.amazonaws.com").rstrip("/") + "/"

    async def _describe_alarms(self, ctx: Context, state: str, limit: int) -> tuple[list[dict[str, Any]], bool]:
        out: list[dict[str, Any]] = []
        token = ""
        prefix = str(ctx.config.get("name_prefix") or "")
        for _ in range(MAX_PAGES):
            q = {"Action": "DescribeAlarms", "Version": "2010-08-01", "StateValue": state,
                 "MaxRecords": str(min(PAGE, limit)), "AlarmTypes.member.1": "MetricAlarm",
                 "AlarmTypes.member.2": "CompositeAlarm"}
            if token:
                q["NextToken"] = token
            if prefix:
                q["AlarmNamePrefix"] = prefix
            status, raw = await self._send(ctx, "GET", self._cw_url(ctx), q, b"", {}, str(ctx.config["region"]),
                                           "monitoring", "DescribeAlarms")
            if status != 200 and not raw.lstrip().startswith(b"<"):  # a proxy's or load balancer's page
                raise self._fail(status, "", "", "DescribeAlarms")
            root = self._xml(raw)
            if status != 200:
                err = next((e for e in root.iter() if _local(e.tag) == "Error"), None)
                code, msg = (_text(err, "Code"), _text(err, "Message")) if err is not None else ("", "")
                raise self._fail(status, code, msg, "DescribeAlarms")
            result = next((e for e in root.iter() if _local(e.tag) == "DescribeAlarmsResult"), None)
            if result is None:
                raise ValueError("unexpected answer from CloudWatch (no DescribeAlarmsResult)")
            for kind in ("MetricAlarms", "CompositeAlarms"):
                for coll in _kids(result, kind):
                    for m in _kids(coll, "member"):
                        out.append({"kind": kind[:-1], "name": _text(m, "AlarmName"), "state": _text(m, "StateValue"),
                                    "reason": _text(m, "StateReason"), "updated": _text(m, "StateUpdatedTimestamp"),
                                    "actions": _text(m, "ActionsEnabled").lower() != "false",
                                    "namespace": _text(m, "Namespace"), "metric": _text(m, "MetricName")})
            token = _text(result, "NextToken")
            if not token or len(out) >= limit:
                break
        return out[:limit], bool(token) or len(out) > limit

    @staticmethod
    def _xml(raw: bytes) -> ElementTree.Element:
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():  # untrusted: no DTD, no entities
            raise ValueError("unexpected answer from CloudWatch (DTD)")
        try:
            return ElementTree.fromstring(raw)
        except ElementTree.ParseError:
            raise ValueError("CloudWatch answered something that is not XML") from None

    # -- Health ----------------------------------------------------------------------------------------------

    def _health_url(self, ctx: Context) -> str:
        r = str(ctx.config.get("health_region") or "us-east-1")
        return str(ctx.config.get("health_endpoint") or f"https://health.{r}.amazonaws.com").rstrip("/") + "/"

    async def _describe_events(self, ctx: Context) -> list[dict[str, Any]]:
        target = "AWSHealth_20160804.DescribeEvents"
        if target not in ALLOWED_TARGETS:  # the read-only guarantee
            raise ValueError("Health target not allowed")
        out: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            flt: dict[str, Any] = {"eventStatusCodes": ["open", "upcoming"]}
            regions = [str(r).strip() for r in ctx.config.get("health_regions") or [] if str(r).strip()]
            if regions:
                flt["regions"] = regions
            doc: dict[str, Any] = {"filter": flt, "maxResults": PAGE, "locale": "en"}
            if token:
                doc["nextToken"] = token
            hdr = {"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": target}
            status, raw = await self._send(ctx, "POST", self._health_url(ctx), {}, json.dumps(doc).encode(), hdr,
                                           str(ctx.config.get("health_region") or "us-east-1"), "health",
                                           "DescribeEvents")
            try:
                res = json.loads(raw)
            except ValueError:
                if status != 200:  # a proxy's or load balancer's page
                    raise self._fail(status, "", "", "DescribeEvents") from None
                raise ValueError("AWS Health answered something that is not JSON") from None
            if not isinstance(res, dict):
                raise ValueError("unexpected answer from AWS Health")
            if status != 200:
                code = str(res.get("__type") or res.get("code") or "").rsplit("#", 1)[-1]
                msg = str(res.get("message") or res.get("Message") or "")
                if code == "SubscriptionRequiredException":
                    raise ValueError("AWS Health needs a Business, Enterprise On-Ramp or Enterprise support plan "
                                     "(SubscriptionRequiredException); turn the option health off")
                raise self._fail(status, code, msg, "DescribeEvents")
            events = res.get("events")
            if not isinstance(events, list):
                raise ValueError("unexpected answer from AWS Health (no events list)")
            out += [e for e in events if isinstance(e, dict)]
            tok = res.get("nextToken")
            token = tok if isinstance(tok, str) and tok else None
            if not token or len(out) >= MAX_EVENTS:
                break
        return out[:MAX_EVENTS]

    # -- poll ------------------------------------------------------------------------------------------------

    @staticmethod
    def _time(v: Any) -> float | None:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        dt = parse_iso(v) if v else None
        return dt.timestamp() if dt else None

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        items: list[Item] = []
        facts: dict[str, Any] = {}
        if cfg.get("alarms", True):
            rules = parse_rules(cfg.get("alarm_severity"))
            default = Severity.parse(str(cfg.get("alarm_default") or "crit"))
            states = [("ALARM", 0)]
            ins = str(cfg.get("insufficient_data") or "off")
            if ins != "off":
                states.append(("INSUFFICIENT_DATA", 1))
            counts = {"ALARM": 0, "INSUFFICIENT_DATA": 0}
            truncated = False
            for state, _ in states:
                rows, more = await self._describe_alarms(ctx, state, MAX_ALARMS)
                truncated = truncated or more
                for a in rows:
                    if not a["name"]:
                        raise ValueError("unexpected answer from CloudWatch (alarm without name)")
                    if a["state"] != state:  # changed between pages, or a server that ignores the filter
                        continue
                    counts[state] += 1
                    if state == "ALARM":
                        low = a["name"].lower()
                        sev = next((s for p, s in rules if fnmatch.fnmatchcase(low, p)), default)
                    else:
                        sev = Severity.parse(ins)
                    t = self._time(a["updated"])
                    items.append(Item(f"alarm/{a['name']}", a["name"], sev, (a["reason"] or state)[:120], since=t,
                                      upstream_ack=not a["actions"],
                                      labels={"kind": "alarm", "state": state, "type": a["kind"],
                                              **({"namespace": a["namespace"]} if a["namespace"] else {}),
                                              **({"metric": a["metric"]} if a["metric"] else {})}))
            facts.update({"alarms_alarm": counts["ALARM"], "alarms_insufficient": counts["INSUFFICIENT_DATA"],
                          "alarms_truncated": truncated})
        if cfg.get("health"):
            sev_map = {**HEALTH_DEFAULTS, **(cfg.get("health_severity") or {})}
            n_open = n_up = 0
            for e in await self._describe_events(ctx):
                arn = str(e.get("arn") or "")
                if not arn:
                    raise ValueError("unexpected answer from AWS Health (event without arn)")
                cat = str(e.get("eventTypeCategory") or "issue")
                status = str(e.get("statusCode") or "open")
                n_up += status == "upcoming"
                n_open += status != "upcoming"
                svc = str(e.get("service") or "AWS")
                region = str(e.get("region") or "global")
                code = str(e.get("eventTypeCode") or "event")
                # AWS_EC2_OPERATIONAL_ISSUE -> "operational issue" (the service is already in the title)
                for pre in (f"AWS_{svc}_".upper(), "AWS_"):
                    if code.upper().startswith(pre) and len(code) > len(pre):
                        code = code[len(pre):]
                        break
                items.append(Item(f"health/{arn}", f"{svc} ({region})", Severity.parse(sev_map.get(cat, "warn")),
                                  code.replace("_", " ").lower()[:80], since=self._time(e.get("startTime")),
                                  labels={"kind": "health", "category": cat, "status": status, "service": svc,
                                          "region": region}))
            facts.update({"health_open": n_open, "health_upcoming": n_up})
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        parts = []
        if ctx.config.get("alarms", True):
            await self._describe_alarms(ctx, "ALARM", 1)
            parts.append("CloudWatch")
        if ctx.config.get("health"):
            await self._describe_events(ctx)
            parts.append("Health")
        return f"connected; {' and '.join(parts) or 'nothing selected'} ({ctx.config['region']})"


# ---- widgets -------------------------------------------------------------------------------------------------------


def _sev_cell(i: Item) -> Cell:
    if i.upstream_ack:
        return Cell("OFF", C_DIM, False)
    if i.severity is Severity.CRIT:
        return Cell("CRIT", C_RED, True)
    if i.severity is Severity.WARN:
        return Cell("WARN", C_YELLOW, True)
    return Cell("INFO" if i.severity is Severity.INFO else "UNKN", C_GREY, False)


class AlarmsWidget:
    """CloudWatch alarms, worst first, then oldest. Alarms with actions disabled are dimmed. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = sorted((i for i in view.items if i.key.startswith("alarm/")),
                         key=lambda i: (i.upstream_ack, -int(i.severity), i.since or 0.0, i.key))
        if self.max:
            rows_in = rows_in[: self.max]
        if "alarms_alarm" not in view.facts:
            notice(canvas, view, "alarms are off" if view.facts else "no data")
            return
        if not rows_in:
            notice(canvas, view, "no alarms")
            return
        rows = [(_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.detail, C_GREY),
                 fmt_age(view.now - i.since) if i.since else "-") for i in rows_in]
        draw_table(canvas, (Column("SEV", 4, 10), Column("ALARM", 8, 9), Column("REASON", 8, 4),
                            Column("AGE", 3, 7, "r")), rows)


class HealthWidget:
    """Open and upcoming AWS Health events: category, service, region, age."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = sorted((i for i in view.items if i.key.startswith("health/")),
                         key=lambda i: (-int(i.severity), i.since or 0.0, i.key))
        if self.max:
            rows_in = rows_in[: self.max]
        if "health_open" not in view.facts:
            notice(canvas, view, "health is off" if view.facts else "no data")
            return
        if not rows_in:
            notice(canvas, view, "no health events")
            return
        rows = []
        for i in rows_in:
            up = i.labels.get("status") == "upcoming"
            rows.append((_sev_cell(i), Cell(i.title, C_WHITE), Cell(("soon: " if up else "") + i.detail, C_GREY),
                         fmt_age(view.now - i.since) if i.since and not up else "-"))
        draw_table(canvas, (Column("SEV", 4, 10), Column("SERVICE", 8, 9), Column("EVENT", 8, 4),
                            Column("AGE", 3, 7, "r")), rows)


AwsPlugin.widgets = {"alarms": AlarmsWidget, "health": HealthWidget}

AlarmsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
HealthWidget.size_hints = SizeHints((32, 8), (80, 12), None, "both")
