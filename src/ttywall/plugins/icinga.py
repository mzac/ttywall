"""icinga plugin: host and service problems from Icinga 2's REST API and event stream (docs/plugins/icinga.md).

``GET /v1/objects/hosts|services`` (filtered to non-OK) and ``GET /v1/status/CIB`` give the picture; ``POST
/v1/events`` (a read-only subscription; one JSON object per line) keeps it current in under a second; a full resync
every ``resync`` seconds repairs anything the stream missed and recycles the stream. Read-only.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice)

EVENT_TYPES = ["StateChange", "AcknowledgementSet", "AcknowledgementCleared", "DowntimeStarted", "DowntimeRemoved"]
SEVERITY_DEFAULTS = {"host_down": "crit", "service_critical": "crit", "service_warning": "warn",
                     "service_unknown": "warn", "soft": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
STREAM_LOST_AFTER = 60.0  # seconds without an event stream before the source is stale
STREAM_CONNECT_WAIT = 2.0  # seconds the resync waits for the new subscription (an event between the two is not lost)
RETRY_START = 1.0  # first back-off of the event stream (seconds), doubling up to 15
MIN_PUBLISH = 0.25  # at most 4 snapshots a second
HOST_ATTRS = ["name", "display_name", "state", "state_type", "last_state_change", "acknowledgement", "downtime_depth",
              "last_check_result"]
# host_name exists on services only: asked of a host, Icinga 2 answers one "Invalid field" error row per host
SERVICE_ATTRS = HOST_ATTRS + ["host_name"]


@dataclass
class Obj:
    host: str
    service: str | None
    state: int
    hard: bool
    since: float
    output: str = ""
    ack: bool = False
    downtimes: int = 0

    @property
    def key(self) -> str:
        return f"service/{self.host}!{self.service}" if self.service else f"host/{self.host}"


@dataclass
class _Stream:
    """State shared between the stream task and the main loop."""

    task: asyncio.Task | None = None
    connected: bool = False
    down_since: float = 0.0
    events: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    error: Exception | None = None  # AuthError: the main loop raises it
    no_stream: bool = False  # the API user may not subscribe: poll instead
    warned: bool = False  # the refusal was logged (a retry that is refused again stays quiet)
    wake: asyncio.Event = field(default_factory=asyncio.Event)


def _oneline(text: Any, n: int = 80) -> str:
    return " ".join(str(text or "").split())[:n]


class IcingaPlugin(Plugin):
    api = 1
    name = "icinga"
    title = "Icinga 2"
    category = "monitoring"
    summary = "Host and service problems from Icinga 2."
    keywords = ('nagios', 'hosts', 'services')
    default_interval = 30.0
    secrets = {"password": "Password of the Icinga ApiUser (read-only permissions, see the docs page)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url", "username"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Icinga API URL",
                    "description": "https://icinga.example.com:5665 (the CA is private: pin it with ca_file)",
                    "x-ttywall": {"order": 1, "group": "Connection"}},
            "username": {"type": "string", "title": "API user",
                         "description": "Name of the ApiUser object (the password is a secret option)",
                         "x-ttywall": {"order": 2, "group": "Connection"}},
            "stream": {"type": "boolean", "default": True, "title": "Use the event stream",
                       "description": "Changes arrive at once; off = poll every interval instead",
                       "x-ttywall": {"order": 3, "group": "Connection"}},
            "resync": {"type": "integer", "minimum": 5, "default": 300, "title": "Full resync every",
                       "description": "Seconds between complete reads that repair anything the stream missed",
                       "x-ttywall": {"order": 4, "group": "Connection", "unit": "s", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each state means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 5, "group": "Problems", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._mono = mono
        self.objs: dict[str, Obj] = {}
        self.cib: Mapping[str, Any] = {}

    # -- requests ------------------------------------------------------------------------------------------

    def _headers(self, ctx: Context) -> dict[str, str]:
        login = aiohttp.encode_basic_auth(str(ctx.config["username"]), ctx.secret("password", required=True) or "")
        return {"Authorization": login, "Accept": "application/json"}

    @staticmethod
    def _check(r: aiohttp.ClientResponse, what: str) -> None:
        if r.status == 401:
            raise AuthError("Icinga rejected the API user or password (HTTP 401)")
        if r.status == 403:
            raise AuthError(f"the Icinga API user may not {what} (HTTP 403): check its permissions in the ApiUser object")
        if r.status != 200:
            raise ConnectionError(f"Icinga answered HTTP {r.status} for {what}")

    async def _get(self, ctx: Context, path: str, params: list[tuple[str, str]] | None = None) -> list[Mapping[str, Any]]:
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, headers=self._headers(ctx)) as r:
            if r.status == 404 and params and any(k == "filter" for k, _ in params):
                # Icinga 2 answers a filter that matches nothing with 404 "No objects found." (all hosts up):
                # an empty result, not an error. A 404 without a filter still means a wrong URL.
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    body = None
                if isinstance(body, dict) and "no objects found" in str(body.get("status", "")).lower():
                    return []
            self._check(r, f"read {path}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"Icinga answered non-JSON for {path}") from None
        res = body.get("results") if isinstance(body, dict) else None
        if not isinstance(res, list):
            raise ValueError(f"unexpected answer from Icinga for {path}")
        return res

    async def _resync(self, ctx: Context) -> None:
        # no spaces in filters: a query string encodes them as "+", which Icinga 2 does not decode, so a filter with
        # spaces silently matches nothing ("No objects found." although services are critical)
        hosts = await self._get(ctx, "/v1/objects/hosts",
                                [("attrs", a) for a in HOST_ATTRS] + [("filter", "host.state!=0")])
        services = await self._get(ctx, "/v1/objects/services",
                                   [("attrs", a) for a in SERVICE_ATTRS] + [("filter", "service.state!=0")])
        for kind, rows in (("host", hosts), ("service", services)):
            for row in rows:
                if isinstance(row, Mapping) and "attrs" not in row and "code" in row:  # an error row, not an object
                    raise ValueError(f"Icinga refused the {kind} query: {_oneline(row.get('status'))[:120]}")
        cib = await self._get(ctx, "/v1/status/CIB")
        try:
            objs: dict[str, Obj] = {}
            for kind, rows in (("host", hosts), ("service", services)):
                for row in rows:
                    a = row["attrs"]
                    if kind == "host":
                        o = Obj(str(row["name"]), None, int(a["state"]), int(a["state_type"]) == 1,
                                float(a.get("last_state_change") or 0))
                    else:
                        host = str(a.get("host_name") or str(row["name"]).partition("!")[0])
                        o = Obj(host, str(row["name"]).partition("!")[2], int(a["state"]), int(a["state_type"]) == 1,
                                float(a.get("last_state_change") or 0))
                    o.output = _oneline((a.get("last_check_result") or {}).get("output"))
                    o.ack = bool(a.get("acknowledgement"))
                    o.downtimes = 1 if int(a.get("downtime_depth") or 0) > 0 else 0
                    if o.state:
                        objs[o.key] = o
            status = cib[0]["status"]
            self.cib = {k: status[k] for k in ("num_hosts_up", "num_hosts_down", "num_services_ok", "num_services_warning",
                                                "num_services_critical", "num_services_unknown") if k in status}
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as e:
            raise ValueError(f"unexpected answer from Icinga ({type(e).__name__})") from None
        self.objs = objs

    # -- the event stream ----------------------------------------------------------------------------------

    async def _stream_loop(self, ctx: Context, st: _Stream) -> None:
        base = str(ctx.config["url"]).rstrip("/")
        body = {"queue": f"ttywall-{ctx.id}", "types": EVENT_TYPES}
        delay = RETRY_START
        while True:
            try:
                # a read-only subscription: POST because Icinga defines it that way, it changes nothing
                async with ctx.http().request("POST", f"{base}/v1/events", json=body, headers=self._headers(ctx),
                                              timeout=aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=None)) as r:
                    if r.status in (403, 404):
                        # the ApiUser lacks the "events/*" permission (Icinga answers 404 for a path it may not use):
                        # keep working by polling every interval instead of going stale
                        st.no_stream = True
                        st.wake.set()
                        if not st.warned:
                            st.warned = True
                            ctx.logger.warning("icinga: the event stream is not allowed for this API user (HTTP %s); "
                                               "polling every %ss instead (grant \"events/*\" for instant updates; "
                                               "it is tried again at every resync)", r.status, int(ctx.interval))
                        return
                    self._check(r, "subscribe to events")
                    st.connected, delay = True, RETRY_START
                    async for raw in r.content:
                        line = raw.strip()
                        if not line:
                            continue
                        try:
                            ev = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(ev, dict):
                            st.events.append((self._now(), ev))
                            st.wake.set()
            except AuthError as e:
                st.error = e
                st.wake.set()
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the stream is retried; the main loop judges the outage
                ctx.logger.debug("icinga event stream ended: %s", type(e).__name__)
            if st.connected:
                st.connected, st.down_since = False, self._mono()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15.0)

    def _apply(self, ev: Mapping[str, Any]) -> None:
        t = ev.get("type")
        if t in ("DowntimeStarted", "DowntimeRemoved"):
            dt = ev.get("downtime") or {}
            host, svc = dt.get("host_name"), dt.get("service_name")
        else:
            host, svc = ev.get("host"), ev.get("service")
        if not host:
            return
        key = f"service/{host}!{svc}" if svc else f"host/{host}"
        o = self.objs.get(key)
        if t == "StateChange":
            state = int(ev["state"])
            if state == 0:
                self.objs.pop(key, None)
                return
            hard = int(ev.get("state_type", 1)) == 1
            output = _oneline((ev.get("check_result") or {}).get("output"))
            if o is None:
                self.objs[key] = Obj(str(host), svc, state, hard, float(ev.get("timestamp") or self._now()), output,
                                     bool(ev.get("acknowledgement")), 1 if int(ev.get("downtime_depth") or 0) > 0 else 0)
            else:
                if o.state != state:
                    o.since = float(ev.get("timestamp") or self._now())
                o.state, o.hard = state, hard
                o.output = output or o.output
        elif o is None:
            return
        elif t == "AcknowledgementSet":
            o.ack = True
        elif t == "AcknowledgementCleared":
            o.ack = False
        elif t == "DowntimeStarted":
            o.downtimes += 1
        elif t == "DowntimeRemoved":
            o.downtimes = max(0, o.downtimes - 1)

    # -- evaluation ----------------------------------------------------------------------------------------

    def _snapshot(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        items: list[Item] = []
        for o in self.objs.values():
            if not o.hard:
                level = Severity.parse(sev["soft"])
            elif o.service is None:
                level = Severity.parse(sev["host_down"])
            else:
                level = Severity.parse(sev[{1: "service_warning", 2: "service_critical"}.get(o.state, "service_unknown")])
            word = ("DOWN" if o.state else "UP") if o.service is None else {1: "WARNING", 2: "CRITICAL", 3: "UNKNOWN"}.get(o.state, "?")
            title = o.host if o.service is None else f"{o.host} / {o.service}"
            detail = ("soft " if not o.hard else "") + (o.output or word)
            labels = {"host": o.host, "kind": "host" if o.service is None else "service"}
            if o.service:
                labels["service"] = o.service
            items.append(Item(o.key, title, level, detail[:90], since=o.since or None,
                              upstream_ack=o.ack or o.downtimes > 0, labels=labels))
        facts: dict[str, Any] = {k.removeprefix("num_"): int(v) for k, v in self.cib.items()}
        # One way of counting everywhere (the summary, the box tag and the list): only HARD states count as down,
        # warning, critical or unknown; a soft state (Icinga is still retrying) is not a problem yet and is counted
        # apart as ``soft`` (the list shows it with severity "soft" only when asked to).
        hard = [o for o in self.objs.values() if o.hard]
        hosts = [o for o in hard if o.service is None and o.state]
        svc = [o for o in hard if o.service is not None]
        total_h = facts.get("hosts_up", 0) + facts.get("hosts_down", 0)
        total_s = sum(facts.get(f"services_{k}", 0) for k in ("ok", "warning", "critical", "unknown"))
        by = {k: sum(1 for o in svc if o.state == n) for k, n in (("warning", 1), ("critical", 2))}
        by["unknown"] = sum(1 for o in svc if o.state not in (1, 2))
        if total_h:
            facts["hosts_down"], facts["hosts_up"] = len(hosts), max(0, total_h - len(hosts))
        if total_s:
            for k, n in by.items():
                facts[f"services_{k}"] = n
            facts["services_ok"] = max(0, total_s - sum(by.values()))
        facts["problems_hosts"] = len(hosts)
        facts["problems_services"] = len(svc)
        facts["soft"] = sum(1 for o in self.objs.values() if not o.hard)
        facts["acked"] = sum(1 for o in hard if o.ack or o.downtimes > 0)
        return Snapshot(items=tuple(items), facts=facts)

    async def run(self, ctx: Context) -> None:
        self.objs, self.cib = {}, {}
        use_stream = bool(ctx.config.get("stream", True))
        want_stream = use_stream
        stream_resync = float(ctx.config.get("resync", 300))
        resync_every = stream_resync if use_stream else ctx.interval
        last_try = 0.0  # when the refused stream was last tried
        retrying = False  # the stream is being tried again after a refusal
        tick = max(0.05, min(ctx.interval / 2, 1.0))
        st = _Stream(down_since=self._mono())
        last_sig: Any = None
        last_pub = last_keep = 0.0
        last_sync = -1e18
        try:
            while True:
                mono = self._mono()
                if use_stream and st.no_stream:  # not allowed to stream: from now on a full read every interval
                    if not retrying:  # the first refusal; a retry counts from when it was started
                        last_try = mono
                    use_stream, resync_every, st.task, retrying = False, ctx.interval, None, False
                elif want_stream and not use_stream and mono - last_try >= stream_resync:
                    # polling because the stream was refused: try the subscription again (the permission may have been
                    # granted since) through the normal (re)open below, with a full read; a refusal again lands in the
                    # branch above on the next pass and stays quiet, a working stream is logged once
                    st.no_stream, st.task, last_try = False, None, mono
                    use_stream, resync_every, last_sync, retrying = True, stream_resync, -1e18, True
                if use_stream and (st.task is None or mono - last_sync >= resync_every):
                    # (re)open the stream before the resync, so that nothing between the two is lost; recycling it at
                    # every resync also ends a half-open connection that never delivers anything
                    if st.task is not None:
                        st.task.cancel()
                        await asyncio.gather(st.task, return_exceptions=True)
                    st.connected, st.down_since, st.wake = False, mono, asyncio.Event()
                    st.task = asyncio.create_task(self._stream_loop(ctx, st), name=f"icinga:{ctx.id}")
                    for _ in range(int(STREAM_CONNECT_WAIT / 0.05)):  # subscribed before the read: no gap in between
                        if st.connected or st.task.done():
                            break
                        await asyncio.sleep(0.05)
                if retrying and st.connected:
                    retrying = False
                    ctx.logger.info("icinga: the event stream works again; instant updates resumed")
                if mono - last_sync >= resync_every:
                    started = self._now()
                    await self._resync(ctx)
                    last_sync = mono
                    st.events = [e for e in st.events if e[0] >= started]  # older ones are in the picture already
                    last_sig = None
                if st.error is not None:
                    raise st.error
                if st.task is not None and st.task.done() and st.error is None:
                    st.task = None  # ended unexpectedly: reopen on the next pass
                events, st.events = st.events, []
                for _, ev in events:
                    try:
                        self._apply(ev)
                    except (KeyError, TypeError, ValueError):
                        ctx.logger.debug("icinga: ignored a malformed event")
                snap = self._snapshot(ctx)
                sig = (tuple((i.key, i.severity, i.detail, i.upstream_ack) for i in snap.items),
                       tuple(sorted(snap.facts.items())))
                mono = self._mono()
                lost = use_stream and not st.connected and mono - st.down_since > STREAM_LOST_AFTER
                if sig != last_sig:
                    if mono - last_pub < MIN_PUBLISH:
                        await asyncio.sleep(MIN_PUBLISH - (mono - last_pub))
                    ctx.publish(snap)
                    last_sig, last_pub, last_keep = sig, self._mono(), self._mono()
                if lost:
                    if mono - last_keep >= ctx.interval:
                        ctx.set_status("stale", "event stream lost")
                        last_keep = mono
                elif mono - last_keep >= ctx.interval / 2:
                    ctx.set_status("fresh")
                    last_keep = mono
                try:
                    await asyncio.wait_for(st.wake.wait(), tick)
                    st.wake.clear()
                except asyncio.TimeoutError:
                    pass
        finally:
            if st.task is not None:
                st.task.cancel()
                await asyncio.gather(st.task, return_exceptions=True)

    async def test(self, ctx: Context) -> str:
        res = await self._get(ctx, "/v1/status/CIB")
        try:
            s = res[0]["status"]
            return f"connected; {s['num_hosts_up'] + s['num_hosts_down']} hosts, {s['num_services_ok'] + s['num_services_warning'] + s['num_services_critical'] + s['num_services_unknown']} services"
        except (KeyError, IndexError, TypeError):
            raise ValueError("unexpected answer from Icinga for /v1/status/CIB") from None


# ---- widgets -------------------------------------------------------------------------------------------------------


class SummaryWidget:
    """Hosts up/down, services by state, open problems. Only hard states count (a soft state is Icinga still
    retrying: it is shown as ``soft N`` and is not a problem); the problem count and the box tag count the same
    objects as the alert list."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "hosts_up" not in f:
            notice(canvas, view, "no data")
            return
        crit = sum(1 for i in view.problems if i.severity is Severity.CRIT and not i.upstream_ack)
        lines = [
            ("hosts", f"{f['hosts_up']} up  {f['hosts_down']} down", C_GREEN if not f["hosts_down"] else C_RED),
            ("services", f"{f['services_ok']} ok  {f['services_warning']} warn  {f['services_critical']} crit  "
                         f"{f['services_unknown']} unkn",
             C_RED if f["services_critical"] else C_YELLOW if f["services_warning"] or f["services_unknown"] else C_GREEN),
            ("problems", f"{len(view.problems)}" + (f"  ({crit} critical, unacknowledged)" if crit else "")
             + (f"  ({f['acked']} acknowledged)" if f.get("acked") else "") if view.problems else "none",
             C_RED if crit else C_YELLOW if view.problems else C_GREEN),
        ]
        if f.get("soft"):
            lines.append(("soft", f"{f['soft']} retrying (not counted)", C_DIM))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))


class AlertsWidget:
    """Hosts and services that are not OK, unacknowledged first, with age. Options: ``max``, ``soft`` (show soft states)."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"},
        "soft": {"type": "boolean", "default": False, "title": "Show soft states"}}}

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


IcingaPlugin.widgets = {"summary": SummaryWidget, "alerts": AlertsWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
AlertsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
