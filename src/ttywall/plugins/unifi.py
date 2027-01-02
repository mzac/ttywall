"""unifi plugin: WAN, devices and client counts of one UniFi Network site (docs/plugins/unifi.md).

Polling, with different rates per endpoint, and never more than 2 requests in flight (the gateway API times
out under bursts). The gateway is called unreachable only after ``unreachable_after`` seconds (180) of failures.
Two API families: the classic ``/proxy/network/api/s/<site>/...`` paths (the only ones with WAN health) and
the official Integration API ``/proxy/network/integration/v1/...``. Read-only: only ``GET``.
"""

from __future__ import annotations

import asyncio
import re
import ssl
import time
from typing import Any, Callable, Mapping
from urllib.parse import quote

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, GraphWidget, Plugin, Series, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, MeterCell,
                                     ProblemsWidget, draw_table, notice, sanitize)

MAX_IN_FLIGHT = 2
HISTORY_EVERY = 300.0  # seconds between reads of the WAN history (its points are 5-minute averages)
HISTORY_SECONDS = 86400
SEVERITY_DEFAULTS = {"wan_down": "crit", "device_offline": "crit", "ap_offline": "warn", "upgrading": "info",
                     "hot": "warn", "memory": "warn", "wan_quality": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
TALKERS = ("off", "hidden", "short", "full")  # the option `talkers`; the last three are how much of a name is kept
NAME_MODES = ("full", "short", "hidden")  # each hides more than the one before
MAX_TALKERS = 20
CLASSIC_OFFLINE = {0, 6, 11}  # disconnected, heartbeat missed, isolated
CLASSIC_BUSY = {4, 5, 7}  # upgrading, provisioning, adopting
CLASSIC_KINDS = {"uap": "ap", "usw": "switch", "ugw": "gateway", "udm": "gateway", "uxg": "gateway",
                 "ucg": "gateway", "udb": "ap"}
INTEG_OFFLINE = {"OFFLINE", "CONNECTION_INTERRUPTED", "ISOLATED"}
INTEG_BUSY = {"UPDATING", "GETTING_READY", "ADOPTING"}


class _Bad(ValueError):
    pass


def _num(v: Any) -> float | None:
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


class UnifiPlugin(Plugin):
    api = 1
    name = "unifi"
    title = "UniFi Network"
    category = "network"
    summary = "Devices, clients and alerts of a UniFi Network controller."
    keywords = ('ubiquiti', 'access points', 'switches', 'wifi')
    default_interval = 10.0
    secrets = {"api_key": "Local API key (X-API-KEY) made by a dedicated local View Only admin"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Gateway URL",
                    "description": "https://gateway.example.com (the self-signed certificate: pin it with `fingerprint`)",
                    "x-ttywall": {"order": 1, "group": "Connection"}},
            "site": {"type": "string", "default": "default", "title": "Site",
                     "description": "Site name (classic: the short name in the URL; integration: name or reference)",
                     "x-ttywall": {"order": 2, "group": "Connection"}},
            "api": {"enum": ["classic", "integration"], "default": "classic", "title": "API family",
                    "description": "classic has WAN health, temperatures and loads; integration is the official, smaller API",
                    "x-ttywall": {"order": 3, "group": "Connection"}},
            "base_path": {"type": "string", "default": "/proxy/network", "title": "Path prefix",
                          "description": "/proxy/network on UniFi OS gateways; empty for a standalone Network Application",
                          "x-ttywall": {"order": 4, "group": "Connection", "advanced": True}},
            "device_interval": {"type": "integer", "minimum": 10, "default": 30, "title": "Device poll",
                                "x-ttywall": {"order": 5, "group": "Rates", "unit": "s", "advanced": True}},
            "client_interval": {"type": "integer", "minimum": 10, "default": 60, "title": "Client poll",
                                "x-ttywall": {"order": 6, "group": "Rates", "unit": "s", "advanced": True}},
            "unreachable_after": {"type": "integer", "minimum": 0, "default": 180, "title": "Unreachable after",
                                  "description": "Seconds of failed requests before the gateway counts as unreachable",
                                  "x-ttywall": {"order": 7, "group": "Rates", "unit": "s", "advanced": True}},
            "temp_warn": {"type": "number", "default": 85, "title": "Temperature warning",
                          "description": "Gateway temperature in degrees C", "x-ttywall": {"order": 8, "group": "Problems", "unit": "C"}},
            "mem_warn": {"type": "number", "default": 90, "title": "Memory warning",
                         "description": "Gateway memory use in percent", "x-ttywall": {"order": 9, "group": "Problems", "unit": "%"}},
            "wan_loss_warn": {"type": "number", "default": 2, "title": "WAN loss warning",
                              "description": "Percent loss (100 minus availability) over 3 polls; 0 turns it off",
                              "x-ttywall": {"order": 10, "group": "Problems", "unit": "%"}},
            "wan_latency_warn": {"type": "number", "default": 150, "title": "WAN latency warning",
                                 "description": "Milliseconds over 3 polls; 0 turns it off",
                                 "x-ttywall": {"order": 11, "group": "Problems", "unit": "ms"}},
            "wan_history": {"type": "boolean", "default": True, "title": "WAN traffic history",
                            "description": "Read the 24 h WAN traffic and latency history every 5 minutes (classic API) for the graph widget",
                            "x-ttywall": {"order": 12, "group": "Rates", "advanced": True}},
            "talkers": {"enum": list(TALKERS), "default": "off", "title": "Top talkers",
                        "description": "The clients using the most traffic now, for the talkers widget (classic API). "
                                       "Client names are personal: full names, short (initials), hidden (client 1, "
                                       "client 2), or off",
                        "x-ttywall": {"order": 14, "group": "Top talkers"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 13, "group": "Problems", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._reset()

    def _reset(self) -> None:
        self.health: list[Mapping[str, Any]] | None = None
        self.devices: list[Mapping[str, Any]] | None = None
        self.clients: Mapping[str, int] | None = None
        self.talk: list[tuple[str, float, float]] | None = None  # (name as the option allows, down, up) in bit/s
        self.breach: dict[str, int] = {}
        self.series: tuple[Series, ...] = ()
        self._sid: str | None = None
        self._site_lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(MAX_IN_FLIGHT)

    # -- requests ------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> Any:
        key = ctx.secret("api_key", required=True)
        base = str(ctx.config["url"]).rstrip("/") + str(ctx.config.get("base_path", "/proxy/network")).rstrip("/")
        async with self._sem:  # at most 2 requests in flight
            async with ctx.http().get(base + path, params=params,
                                      headers={"X-API-KEY": key or "", "Accept": "application/json"}) as r:
                if r.status == 401:
                    raise AuthError("the gateway rejected the API key (HTTP 401)")
                if r.status == 403:
                    raise AuthError(f"the API key may not read {path.split('?')[0]} (HTTP 403): check that its "
                                    "admin has the View Only role or more")
                if r.status != 200:
                    raise ConnectionError(f"gateway answered HTTP {r.status} for {path}")
                try:
                    return await r.json(content_type=None)
                except ValueError:
                    raise ValueError(f"gateway answered non-JSON for {path}") from None

    async def _wan_history(self, ctx: Context) -> tuple[Series, ...]:
        """The 24 h WAN history of the dashboard API (read-only GET): 5-minute points with average and peak rates,
        latency and packet loss, as series ``wan.rx``, ``wan.rx_max``, ``wan.tx``, ``wan.tx_max`` (bit/s),
        ``wan.latency``, ``wan.latency_max`` (ms) and ``wan.loss`` (%)."""
        site = quote(str(ctx.config.get("site", "default")), safe="")
        body = await self._get(ctx, f"/v2/api/site/{site}/aggregated-dashboard", {"historySeconds": str(HISTORY_SECONDS)})
        return parse_wan_history(body)

    async def _site_id(self, ctx: Context) -> str:
        async with self._site_lock:  # device and client polls may ask at the same time
            if self._sid is None:
                want = str(ctx.config.get("site", "default")).lower()
                body = await self._get(ctx, "/integration/v1/sites", {"limit": "200"})
                for s in _data(body):
                    if want in (str(s.get("internalReference", "")).lower(), str(s.get("name", "")).lower()):
                        self._sid = str(s["id"])
                        break
                else:
                    raise ValueError(f"site {want!r} not found on the gateway")
            return self._sid

    async def _fetch(self, ctx: Context, what: str) -> Any:
        site = quote(str(ctx.config.get("site", "default")), safe="")
        if ctx.config.get("api", "classic") == "classic":
            path = {"health": "stat/health", "device": "stat/device", "sta": "stat/sta"}[what]
            return _data(await self._get(ctx, f"/api/s/{site}/{path}"))
        sid = quote(await self._site_id(ctx), safe="")
        if what == "device":
            rows: list[Mapping[str, Any]] = []
            while True:
                body = await self._get(ctx, f"/integration/v1/sites/{sid}/devices", {"limit": "200", "offset": str(len(rows))})
                page = _data(body)
                rows += page
                if not page or len(rows) >= int(body.get("totalCount", len(rows))) or len(rows) > 5000:
                    return rows
        body = await self._get(ctx, f"/integration/v1/sites/{sid}/clients", {"limit": "1"})
        if not isinstance(body, dict) or "totalCount" not in body:
            raise _Bad("no totalCount")
        return int(body["totalCount"])

    # -- the loop ------------------------------------------------------------------------------------------

    async def run(self, ctx: Context) -> None:
        self._reset()
        cfg = ctx.config
        integration = cfg.get("api", "classic") == "integration"
        every = {"health": ctx.interval, "device": float(cfg.get("device_interval", 30)),
                 "sta": float(cfg.get("client_interval", 60))}
        if integration:
            del every["health"]  # the Integration API has no WAN health
        limit = float(cfg.get("unreachable_after", 180))
        last = {k: -1e18 for k in every}
        failing: dict[str, float] = {}
        last_sig: Any = None
        history = not integration and bool(cfg.get("wan_history", True))
        hist_at = -1e18
        while True:
            now = self._now()
            if history and now - hist_at >= HISTORY_EVERY - 1e-9:
                hist_at = now
                try:
                    self.series = await self._wan_history(ctx)
                except AuthError:
                    history = False  # the key may read the rest but not this: the graph is off, the source stays up
                    ctx.logger.warning("unifi: the API key may not read the WAN history; the graph has no data")
                except (asyncio.CancelledError, KeyboardInterrupt):
                    raise
                except Exception as e:  # noqa: BLE001 an older controller without the endpoint must not fail the source
                    ctx.logger.debug("unifi WAN history failed: %s", type(e).__name__)
            due = [k for k in every if now - last[k] >= every[k] - 1e-9]
            results = await asyncio.gather(*(self._fetch(ctx, k) for k in due), return_exceptions=True)
            for k, res in zip(due, results):
                if isinstance(res, AuthError):
                    raise res
                if isinstance(res, (asyncio.CancelledError, KeyboardInterrupt)):
                    raise res
                last[k] = now
                if isinstance(res, BaseException) and not _transient(res):
                    raise res  # a malformed answer, a wrong site, a certificate that does not match: no grace
                if isinstance(res, BaseException):
                    failing.setdefault(k, now)
                    ctx.logger.debug("unifi %s request failed: %s", k, type(res).__name__)
                    continue
                failing.pop(k, None)
                try:
                    self._store(ctx, k, res)
                except (KeyError, TypeError, AttributeError, ValueError, _Bad) as e:
                    raise ValueError(f"unexpected answer from the gateway for {k} ({type(e).__name__})") from None
            stuck = [k for k, t in failing.items() if now - t >= limit]
            if stuck:
                raise ConnectionError(f"gateway unreachable for {int(now - min(failing[k] for k in stuck))}s "
                                      f"({', '.join(stuck)})")
            if self._ready(integration):
                try:
                    items, facts = self._evaluate(ctx)
                except (KeyError, TypeError, AttributeError, ValueError) as e:
                    raise ValueError(f"unexpected answer from the gateway ({type(e).__name__})") from None
                sig = (tuple((i.key, i.severity, i.detail) for i in items), tuple(sorted(facts.items(), key=str)),
                       tuple((x.name, len(x.points), x.points[-1] if x.points else None) for x in self.series))
                if sig != last_sig:
                    ctx.publish(Snapshot(items=tuple(items), facts=facts, series=self.series))
                    last_sig = sig
                else:
                    ctx.set_status("fresh")
            await asyncio.sleep(ctx.interval)

    def _ready(self, integration: bool) -> bool:
        return self.devices is not None and self.clients is not None and (integration or self.health is not None)

    async def test(self, ctx: Context) -> str:
        self._reset()
        if ctx.config.get("api", "classic") == "classic":
            rows = await self._fetch(ctx, "device")
            return f"connected; site {ctx.config.get('site', 'default')}, {len(rows)} devices"
        await self._site_id(ctx)
        return f"connected; site {ctx.config.get('site', 'default')} found (integration API)"

    # -- parsing -------------------------------------------------------------------------------------------

    def _store(self, ctx: Context, what: str, res: Any) -> None:
        if what == "health":
            if not isinstance(res, list):
                raise _Bad("list")
            self.health = res
            for w in res:
                if w.get("subsystem") in ("wan", "wan2"):
                    self._quality(ctx, str(w["subsystem"]), w)
        elif what == "device":
            if not isinstance(res, list):
                raise _Bad("list")
            self.devices = res
        else:
            if isinstance(res, int):
                self.clients = {"total": res, "wired": -1, "wireless": -1}
            else:
                if not isinstance(res, list):
                    raise _Bad("list")
                wired = sum(1 for c in res if c.get("is_wired"))
                mode = ctx.config.get("talkers", "off")
                self.talk = top_talkers(res, mode) if mode in NAME_MODES else None
                self.clients = {"total": len(res), "wired": wired, "wireless": len(res) - wired}

    def _quality(self, ctx: Context, sub: str, w: Mapping[str, Any]) -> None:
        stats = next(iter((w.get("uptime_stats") or {}).values()), {}) if isinstance(w.get("uptime_stats"), dict) else {}
        avail, lat = _num(stats.get("availability")), _num(stats.get("latency_average"))
        loss_max, lat_max = float(ctx.config.get("wan_loss_warn", 2)), float(ctx.config.get("wan_latency_warn", 150))
        self.breach[f"{sub}/loss"] = self.breach.get(f"{sub}/loss", 0) + 1 if (
            loss_max and avail is not None and 100 - avail > loss_max) else 0
        self.breach[f"{sub}/lat"] = self.breach.get(f"{sub}/lat", 0) + 1 if (
            lat_max and lat is not None and lat > lat_max) else 0

    # -- evaluation ----------------------------------------------------------------------------------------

    def _evaluate(self, ctx: Context) -> tuple[list[Item], dict[str, Any]]:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        items: list[Item] = []
        facts: dict[str, Any] = {}
        temp_warn, mem_warn = float(cfg.get("temp_warn", 85)), float(cfg.get("mem_warn", 90))
        for w in self.health or []:
            sub = str(w.get("subsystem"))
            if sub not in ("wan", "wan2"):
                continue
            status = str(w.get("status", "unknown"))
            label = "WAN" if sub == "wan" else "WAN 2"
            facts[f"{sub}/status"] = status
            facts[f"{sub}/ip"] = str(w.get("wan_ip") or "")
            stats = next(iter((w.get("uptime_stats") or {}).values()), {}) if isinstance(w.get("uptime_stats"), dict) else {}
            if _num(stats.get("latency_average")) is not None:
                facts[f"{sub}/latency"] = _num(stats["latency_average"])
            if _num(stats.get("availability")) is not None:
                facts[f"{sub}/loss"] = round(100 - float(_num(stats["availability"]) or 0), 2)
            if status in ("error", "warning"):
                items.append(Item(f"wan/{sub}", label, Severity.parse(sev["wan_down"]),
                                  "down" if status == "error" else "degraded or failed over",
                                  labels={"kind": "wan"}))
            elif status != "unknown":
                items.append(Item(f"wan/{sub}", label, Severity.OK, str(w.get("wan_ip") or "up"), labels={"kind": "wan"}))
            if self.breach.get(f"{sub}/loss", 0) >= 3:
                items.append(Item(f"wanloss/{sub}", f"{label} loss", Severity.parse(sev["wan_quality"]),
                                  f"loss {facts.get(f'{sub}/loss')}% for 3 polls", labels={"kind": "wan"}))
            if self.breach.get(f"{sub}/lat", 0) >= 3:
                items.append(Item(f"wanlat/{sub}", f"{label} latency", Severity.parse(sev["wan_quality"]),
                                  f"latency {facts.get(f'{sub}/latency')} ms for 3 polls", labels={"kind": "wan"}))
        total = online = 0
        seen: set[str] = set()
        for d in self.devices or []:
            kind, state = self._classify(d)
            if state == "ignore":
                continue
            mac = str(d.get("macAddress") or d.get("mac") or d.get("id") or "?")
            # a "/" would split the fact keys; two devices with one name must not share an item
            name = " ".join(str(d.get("name") or mac).replace("/", "_").split())[:60] or mac
            if name in seen:
                name = f"{name} {mac[-5:]}"
            seen.add(name)
            total += 1
            online += state == "online"
            facts[f"dev/{name}/state"] = state
            facts[f"dev/{name}/kind"] = kind
            facts[f"dev/{name}/version"] = str(d.get("version") or d.get("firmwareVersion") or "")
            labels = {"host": name, "kind": kind}
            if state == "offline":
                items.append(Item(f"device/{name}", name, Severity.parse(sev["ap_offline" if kind == "ap" else "device_offline"]),
                                  f"{kind} offline", labels=labels))
            elif state == "busy":
                items.append(Item(f"device/{name}", name, Severity.parse(sev["upgrading"]), "upgrading or provisioning",
                                  labels=labels))
            else:
                items.append(Item(f"device/{name}", name, Severity.OK, "online", labels=labels))
            if kind == "gateway" and state == "online":
                stats = d.get("system-stats") if isinstance(d.get("system-stats"), dict) else {}
                temp, mem = _temp(d), _num(stats.get("mem"))
                facts.update({k: v for k, v in (("gw/temp", temp), ("gw/mem", mem), ("gw/cpu", _num(stats.get("cpu")))) if v is not None})
                if temp is not None and temp >= temp_warn:
                    items.append(Item(f"hot/{name}", f"{name} temperature", Severity.parse(sev["hot"]), f"{temp:.0f} C",
                                      labels=labels))
                if mem is not None and mem >= mem_warn:
                    items.append(Item(f"mem/{name}", f"{name} memory", Severity.parse(sev["memory"]), f"{mem:.0f}% used",
                                      labels=labels))
        facts.update({"devices": total, "devices_online": online})
        strip = _strip(facts)
        if strip:
            facts["strip"] = strip  # for the core strip widget
        if self.clients is not None:
            facts["clients"] = self.clients["total"]
            if self.clients["wired"] >= 0:
                facts["clients_wired"], facts["clients_wireless"] = self.clients["wired"], self.clients["wireless"]
        if cfg.get("talkers", "off") in NAME_MODES:
            facts["talk/on"] = self.talk is not None  # False: this API family reports no rates
            for n, (name, down, up) in enumerate(self.talk or [], 1):
                facts.update({f"talk/{n}/name": name, f"talk/{n}/down": down, f"talk/{n}/up": up})
        return items, facts

    @staticmethod
    def _classify(d: Mapping[str, Any]) -> tuple[str, str]:
        """(kind: gateway|switch|ap, state: online|offline|busy|ignore)."""
        if "state" in d and isinstance(d["state"], str):  # Integration API
            kind = "ap" if "accessPoint" in (d.get("features") or []) else (
                "gateway" if "gateway" in str(d.get("model", "")).lower() or "UDM" in str(d.get("model", "")) else "switch")
            st = d["state"]
            return kind, ("offline" if st in INTEG_OFFLINE else "busy" if st in INTEG_BUSY else
                          "online" if st == "ONLINE" else "ignore")
        kind = CLASSIC_KINDS.get(str(d.get("type")), "switch")
        if d.get("adopted") is False:
            return kind, "ignore"
        st = int(d.get("state", 1))
        return kind, "offline" if st in CLASSIC_OFFLINE else "busy" if st in CLASSIC_BUSY else "online"


def _short_name(name: str) -> str:
    """Initials, at most three: ``alex-phone`` is ``A.P.``."""
    return "".join(w[0].upper() + "." for w in re.split(r"[\W_]+", name)[:3] if w)


def _shown_name(name: str, mode: str) -> str:
    return "" if mode == "hidden" else _short_name(name) if mode == "short" else name


def top_talkers(rows: list[Mapping[str, Any]], mode: str) -> list[tuple[str, float, float]]:
    """The busiest clients of a classic ``stat/sta`` answer: ``(name, download, upload)`` in bit/s, busiest first.
    The controller's byte rates are seen from its own port or radio, so what it sends is the client's download.
    No address or MAC is kept, and of the name only what ``mode`` allows. VERIFY the rate fields on your firmware."""
    out = []
    for c in rows:
        pre = "wired-" if c.get("is_wired") else ""
        down, up = (8 * max(0.0, _num(c.get(f"{pre}{d}_bytes-r")) or 0.0) for d in ("tx", "rx"))
        if down + up < float("inf") and round(down) + round(up) > 0:  # under half a bit/s is no traffic
            name = sanitize(str(c.get("name") or c.get("hostname") or "unnamed"))[:40]
            out.append((_shown_name(name, mode), round(down), round(up)))
    out.sort(key=lambda t: (-(t[1] + t[2]), t[0]))
    return out[:MAX_TALKERS]


def _bps(v: float) -> str:
    for div, suf in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if v >= div:
            return f"{v / div:.1f}{suf}"
    return f"{v:.0f}"


def parse_wan_history(body: Any) -> tuple[Series, ...]:
    """``wan_activity.total_activity.history`` of the aggregated dashboard answer as series (empty when absent)."""
    try:
        hist = body["wan_activity"]["total_activity"]["history"]
    except (KeyError, TypeError):
        return ()
    if not isinstance(hist, list):
        return ()
    cols = (("wan.rx", "bit/s", "avg_rx_rate_bps"), ("wan.rx_max", "bit/s", "max_rx_rate_bps"),
            ("wan.tx", "bit/s", "avg_tx_rate_bps"), ("wan.tx_max", "bit/s", "max_tx_rate_bps"),
            ("wan.latency", "ms", "avg_latency_ms"), ("wan.latency_max", "ms", "max_latency_ms"),
            ("wan.loss", "%", "avg_packet_loss_pct"))
    out = []
    for name, unit, key in cols:
        pts = []
        for h in hist:
            if not isinstance(h, dict):
                continue
            t, v = _num(h.get("timestamp")), _num(h.get(key))
            if t is not None and v is not None:  # a point without the value is a gap, not a zero
                pts.append((t / 1000.0, v))
        out.append(Series(name, unit, tuple(pts)))
    return tuple(out) if any(x.points for x in out) else ()


def _transient(e: BaseException) -> bool:
    """Failures that are normal on a busy gateway (timeouts, resets, 5xx): they count towards unreachable_after.
    A certificate that does not match (CA or pinned fingerprint) is never transient."""
    if isinstance(e, (ssl.SSLError, aiohttp.ClientSSLError, aiohttp.ClientConnectorCertificateError,
                      aiohttp.ServerFingerprintMismatch)):
        return False
    return isinstance(e, (ConnectionError, OSError, asyncio.TimeoutError, aiohttp.ClientError))


def _data(body: Any) -> list[Mapping[str, Any]]:
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise ValueError("unexpected answer from the gateway (no data list)")
    return body["data"]


def _temp(d: Mapping[str, Any]) -> float | None:
    t = _num(d.get("general_temperature"))
    temps = [_num(x.get("value")) for x in d.get("temperatures") or [] if isinstance(x, dict)]
    temps = [x for x in temps if x is not None] + ([t] if t is not None else [])
    return max(temps) if temps else None


# ---- widgets -------------------------------------------------------------------------------------------------------


class SummaryWidget:
    """WAN state and quality, devices online, clients, gateway load."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "devices" not in f:
            notice(canvas, view, "no data")
            return
        lines: list[tuple[str, str, int]] = []
        for sub, label in (("wan", "wan"), ("wan2", "wan2")):
            if f"{sub}/status" in f:
                st = f[f"{sub}/status"]
                bits = [st, f[f"{sub}/ip"]] + ([f"{f[f'{sub}/latency']:.0f} ms"] if f"{sub}/latency" in f else []) + (
                    [f"loss {f[f'{sub}/loss']}%"] if f.get(f"{sub}/loss") else [])
                lines.append((label, "  ".join(b for b in bits if b), C_GREEN if st == "ok" else C_RED))
        lines.append(("devices", f"{f['devices_online']}/{f['devices']} online",
                      C_GREEN if f["devices_online"] == f["devices"] else C_RED))
        if "clients" in f:
            extra = f"  ({f['clients_wired']} wired, {f['clients_wireless']} wifi)" if "clients_wired" in f else ""
            lines.append(("clients", f"{f['clients']}{extra}", C_GREY))
        if "gw/cpu" in f or "gw/mem" in f:
            bits = [f"cpu {f['gw/cpu']:.0f}%"] if "gw/cpu" in f else []
            bits += [f"mem {f['gw/mem']:.0f}%"] if "gw/mem" in f else []
            bits += [f"{f['gw/temp']:.0f} C"] if "gw/temp" in f else []
            lines.append(("gateway", "  ".join(bits), C_GREY))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg == C_RED)


class WanWidget:
    """One row per WAN uplink: state, latency, packet loss, address."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        subs = [(sub, label) for sub, label in (("wan", "WAN"), ("wan2", "WAN 2")) if f.get(f"{sub}/status")]
        if not subs:
            notice(canvas, view, "no WAN data" if "devices" in f else "no data")
            return
        stale = view.status.state.value != "fresh"
        bad = {i.key: i.severity for i in view.items if i.key.startswith("wan")}
        rows = []
        for sub, label in subs:
            st = str(f[f"{sub}/status"])
            word, fg = {"ok": ("UP", C_GREEN), "warning": ("DEGRADED", C_YELLOW),
                        "error": ("DOWN", C_RED)}.get(st, ("UNKNOWN", C_GREY))
            if stale:
                word, fg = "STALE", C_GREY
            old = C_GREY if stale else C_WHITE
            lat, loss = f.get(f"{sub}/latency"), f.get(f"{sub}/loss")
            rows.append((Cell(label, C_WHITE), Cell(word, fg, True),
                         Cell("-" if lat is None else f"{lat:.0f} ms", C_YELLOW if f"wanlat/{sub}" in bad and not stale else old),
                         Cell("-" if loss is None else f"{loss:g}%", C_YELLOW if f"wanloss/{sub}" in bad and not stale else old),
                         Cell(str(f.get(f"{sub}/ip") or "-"), C_GREY)))
        draw_table(canvas, (Column("UPLINK", 6, 10), Column("STATE", 8, 9), Column("LATENCY", 7, 7, "r"),
                            Column("LOSS", 5, 6, "r"), Column("ADDRESS", 15, 3)), rows)


class DevicesWidget:
    """Adopted devices: state, kind, firmware. Options: ``max``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        names = sorted({k.split("/")[1] for k in view.facts if k.startswith("dev/")})
        if not names:
            notice(canvas, view, "no devices" if "devices" in view.facts else "no data")
            return
        order = {"offline": 0, "busy": 1, "online": 2}
        names.sort(key=lambda n: (order.get(view.facts[f"dev/{n}/state"], 3), n))
        if self.max:
            names = names[: self.max]
        rows = []
        for n in names:
            st = view.facts[f"dev/{n}/state"]
            fg = {"online": C_GREEN, "busy": C_YELLOW}.get(st, C_RED)
            rows.append((Cell(n, C_WHITE), Cell(st.upper() if st != "online" else st, fg, st != "online"),
                         str(view.facts[f"dev/{n}/kind"]), str(view.facts.get(f"dev/{n}/version") or "-")))
        draw_table(canvas, (Column("DEVICE", 6, 10, max_width=28), Column("STATE", 6, 9), Column("KIND", 4, 4),
                            Column("FIRMWARE", 8, 2)), rows)


class TalkersWidget:
    """The clients using the most traffic now: name, download and upload rate (bit/s), a bar of the two together.
    Options: ``max``, ``names``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "maximum": MAX_TALKERS, "default": 10, "title": "Most rows shown"},
        "names": {"enum": list(NAME_MODES), "title": "Names in this box",
                  "description": "Show less of a name than the source keeps; it can never show more"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o.get("max") or 10)
        self.names = str(o.get("names") or "full")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "devices" not in f:
            notice(canvas, view, "no data")
            return
        if "talk/on" not in f:
            notice(canvas, view, "top talkers are off: option talkers")
            return
        if not f["talk/on"]:
            notice(canvas, view, "top talkers need the classic API")
            return
        found = []
        for n in range(1, self.max + 1):
            if f"talk/{n}/name" not in f:
                break
            found.append((n, str(f[f"talk/{n}/name"]), float(f[f"talk/{n}/down"]), float(f[f"talk/{n}/up"])))
        if not found:
            notice(canvas, view, "no traffic")
            return
        stale = view.status.state.value != "fresh"
        top = max(down + up for _, _, down, up in found)
        rows = []
        for n, name, down, up in found:
            if self.names == "hidden" or not name:
                name = f"client {n}"
            elif self.names == "short" and not re.fullmatch(r"(\w\.)+", name):  # initials already: keep them
                name = _short_name(name)
            rows.append((Cell(name, C_GREY if stale else C_WHITE), Cell(_bps(down), C_GREY if stale else C_GREEN),
                         Cell(_bps(up), C_GREY), MeterCell("", C_GREY if stale else C_GREEN, False,
                                                           (down + up) / top, 12)))
        draw_table(canvas, (Column("CLIENT STALE" if stale else "CLIENT", 12, 10, max_width=28),
                            Column("DOWN", 7, 9, "r"), Column("UP", 7, 8, "r"), Column("", 6, 3)), rows, hide_empty=False)


UnifiPlugin.widgets = {"summary": SummaryWidget, "devices": DevicesWidget, "problems": ProblemsWidget, "graph": GraphWidget,
                        "wan": WanWidget, "talkers": TalkersWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
WanWidget.size_hints = SizeHints((32, 3), (60, 4), (100, 6), "both")
DevicesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
TalkersWidget.size_hints = SizeHints((40, 8), (60, 12), (80, 22), "both")


def _strip(facts: dict[str, Any]) -> str:
    """Short text for the core strip widget: ``ok 14 ms`` (WAN status and latency), ``down`` or ``degraded``, then
    ``2 off`` when devices are offline."""
    wan = facts.get("wan/status")
    parts = []
    if wan is not None:
        word = {"ok": "ok", "error": "down", "warning": "degraded"}.get(str(wan), str(wan))
        lat = facts.get("wan/latency")
        parts.append(f"{word} {lat:.0f} ms" if word == "ok" and isinstance(lat, (int, float)) else word)
    off = int(facts.get("devices", 0)) - int(facts.get("devices_online", 0))
    if off > 0:
        parts.append(f"{off} off")
    return " ".join(parts)
