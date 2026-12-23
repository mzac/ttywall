"""mikrotik plugin: RouterOS 7 health, interfaces and BGP/OSPF state over the REST API (docs/plugins/mikrotik.md).

Read-only: only ``GET /rest/system/resource``, ``/rest/system/health``, ``/rest/interface``,
``/rest/routing/bgp/session``, ``/rest/routing/ospf/neighbor`` and ``/rest/ip/dhcp-server/lease``. RouterOS answers every value as a string.
"""

from __future__ import annotations

import base64
import fnmatch
import re
import time
from collections import deque
from dataclasses import replace
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Series, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import GraphWidget, SizeHints
import ttywall.plugins._rates as R
from ttywall.plugins._common import (C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, SEV_WORD, Cell, ProblemsWidget,
                                     draw_table, fmt_age, fmt_num, meter_row, notice, threshold_severity)

SEVERITY_DEFAULTS = {"interface_down": "warn", "interface_flapping": "warn", "bgp_down": "crit", "ospf_down": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
# OSPF neighbour states that are normal: Full, and 2-Way between two routers that are neither DR nor BDR
_OSPF_FINE = {"full", "2-way", "2way", "twoway"}
_BY_LABEL = {s.label: s for s in Severity}
_UPTIME = re.compile(r"(\d+)([wdhms])")
_UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}


def _flag(v: Any) -> bool:
    return v is True or str(v).lower() in ("true", "yes")


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError("number expected") from None


def _uptime(v: Any) -> float | None:
    """'1w2d3h4m5s' -> seconds."""
    if not isinstance(v, str) or not v:
        return None
    parts = _UPTIME.findall(v)
    return float(sum(int(n) * _UNITS[u] for n, u in parts)) if parts else None


def _rows(body: Any, what: str) -> list[Mapping[str, Any]]:
    if not isinstance(body, list) or not all(isinstance(r, dict) for r in body):
        raise ValueError(f"{what}: list of objects expected")
    return body


class MikrotikPlugin(Plugin):
    api = 1
    name = "mikrotik"
    title = "MikroTik RouterOS"
    category = "network"
    summary = "RouterOS health, interfaces and BGP/OSPF state."
    keywords = ("router", "routeros", "bgp", "ospf", "interfaces", "switch")
    default_interval = 30.0
    secrets = {"password": "Password of the read-only RouterOS user"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url", "username"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Router URL",
                    "description": "Base URL of the RouterOS REST API (www-ssl service), e.g. "
                                   "https://router1.example.net (the plugin adds /rest)",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "User name",
                         "description": "A RouterOS user of a group with the read and api/rest-api policies only",
                         "x-ttywall": {"order": 2}},
            "interfaces": {"type": "array", "items": {"type": "string"}, "title": "Watched interfaces",
                           "description": "One per line, names or patterns (ether*, sfp-sfpplus1). Empty means all "
                                          "enabled interfaces; ports nobody plugs in are then down: list the ones that matter",
                           "x-ttywall": {"order": 3}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored interfaces",
                       "description": "One per line, names or patterns that are never a problem (bridge*, vlan*)",
                       "x-ttywall": {"order": 4}},
            "bgp": {"type": "boolean", "default": True, "title": "BGP sessions",
                    "description": "Show BGP sessions (a router without the routing package has none)",
                    "x-ttywall": {"order": 5}},
            "ospf": {"type": "boolean", "default": True, "title": "OSPF neighbours",
                     "description": "Show OSPF neighbours (a vanished neighbour is not listed by RouterOS)",
                     "x-ttywall": {"order": 6}},
            "dhcp": {"type": "boolean", "default": True, "title": "DHCP leases",
                     "description": "Count the bound DHCP leases of the router's DHCP servers",
                     "x-ttywall": {"order": 7}},
            "cpu_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 80, "title": "CPU warning at",
                         "x-ttywall": {"order": 8, "unit": "%", "advanced": True}},
            "cpu_crit": {"type": "number", "minimum": 0, "maximum": 100, "default": 95, "title": "CPU critical at",
                         "x-ttywall": {"order": 9, "unit": "%", "advanced": True}},
            "temp_warn": {"type": "number", "default": 65, "title": "Temperature warning at",
                          "x-ttywall": {"order": 10, "unit": "C", "advanced": True}},
            "temp_crit": {"type": "number", "default": 80, "title": "Temperature critical at",
                          "x-ttywall": {"order": 11, "unit": "C", "advanced": True}},
            "flap_count": {"type": "integer", "minimum": 2, "default": 3, "title": "Flapping after",
                           "description": "Link-down events within the window that make an interface flapping",
                           "x-ttywall": {"order": 12, "advanced": True}},
            "flap_window": {"type": "integer", "minimum": 60, "default": 600, "title": "Flapping window",
                            "x-ttywall": {"order": 13, "unit": "s", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 14, "advanced": True}},
            **R.schema(15),
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._downs: dict[str, deque[tuple[float, int]]] = {}  # interface -> (time, link-downs counter)
        self._bytes: dict[str, tuple[float, int, int]] = {}  # interface -> (time, rx-byte, tx-byte) of the last poll
        self._graphs: R.RateGraphs | None = None

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        return R.check_graphs(options)

    # ---- traffic graphs

    def _rate_graphs(self, ctx: Context) -> R.RateGraphs:
        if self._graphs is None:
            self._graphs = R.RateGraphs(ctx.config.get("graphs"), int(ctx.config.get("graph_step", R.DEFAULT_STEP)))
        return self._graphs

    def _graph_reset(self) -> None:
        if self._graphs is not None:
            self._graphs.reset()

    def _graph_feed(self, ctx: Context, now: float, ifaces: Any) -> tuple[Series, ...]:
        graphs = self._rate_graphs(ctx)
        rows = {str(r["name"]): r for r in _rows(ifaces, "interface") if not _flag(r.get("disabled"))}
        period = float(ctx.config.get("sample_interval") or ctx.interval)
        for name, pattern in graphs.graphs:
            found = R.first_match(pattern, [(n, (n,)) for n in rows])
            if found is None:
                continue
            for direction, field in (("rx", "rx-byte"), ("tx", "tx-byte")):
                v = _num(rows[found].get(field))
                graphs.add(name, direction, now, None if v is None else int(v), R.max_gap(period), counter=found)
        return graphs.series()

    async def _sample(self, ctx: Context) -> Snapshot | None:
        ifaces = await self._get(ctx, "/interface", params={".proplist": "name,disabled,rx-byte,tx-byte"})
        series = self._graph_feed(ctx, self._now(), ifaces)
        return Snapshot(partial=True, series=series) if series else None

    async def run(self, ctx: Context) -> None:
        every = ctx.config.get("sample_interval") if ctx.config.get("graphs") else None
        await R.sample_loop(self, ctx, float(every) if every else None, self._sample, self._graph_reset)

    async def _get(self, ctx: Context, path: str, optional: bool = False, params: Mapping[str, str] | None = None) -> Any:
        pw = ctx.secret("password", required=True) or ""
        user = str(ctx.config["username"])
        headers = {"Accept": "application/json",
                   "Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/rest{path}", headers=headers, params=params) as r:
            if r.status in (401, 403):
                raise AuthError(f"RouterOS rejected the credentials (HTTP {r.status}); check the user name, the "
                                "password and the user group's policies")
            if optional and r.status in (400, 404):
                return None  # package or sensor not present on this router
            if r.status != 200:
                raise ConnectionError(f"RouterOS answered HTTP {r.status} for {path}")
            try:
                return await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"RouterOS answered non-JSON for {path}") from None

    async def poll(self, ctx: Context) -> Snapshot:
        res = await self._get(ctx, "/system/resource")
        health = await self._get(ctx, "/system/health", optional=True)
        ifaces = await self._get(ctx, "/interface")
        read_at = self._now()     # the counters' own time: the requests below may take a while
        bgp = await self._get(ctx, "/routing/bgp/session", optional=True) if ctx.config.get("bgp", True) else None
        ospf = await self._get(ctx, "/routing/ospf/neighbor", optional=True) if ctx.config.get("ospf", True) else None
        # only the status column of each lease: a big lease table stays a small answer
        leases = (await self._get(ctx, "/ip/dhcp-server/lease", optional=True, params={".proplist": "status"})
                  if ctx.config.get("dhcp", True) else None)
        try:
            snap = self._build(ctx, self._now(), res, health, ifaces, bgp, ospf, leases)
            if ctx.config.get("graphs"):
                snap = replace(snap, series=self._graph_feed(ctx, read_at, ifaces))
            return snap
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from RouterOS ({type(e).__name__})") from None

    # ---- building -----------------------------------------------------------------------------------------

    def _build(self, ctx: Context, now: float, res: Any, health: Any, ifaces: Any, bgp: Any, ospf: Any,
               leases: Any = None) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        if not isinstance(res, dict) or "cpu-load" not in res:
            raise ValueError("resource fields missing")
        cpu = _num(res["cpu-load"])
        total, free = _num(res.get("total-memory")), _num(res.get("free-memory"))
        mem = round(100.0 * (total - free) / total, 1) if total and free is not None else None
        name = str(res.get("board-name") or "router")[:40]
        facts: dict[str, Any] = {
            "kind": "mikrotik", "cpu": cpu, "mem": mem, "version": str(res.get("version") or "")[:30],
            "board": name, "uptime": _uptime(res.get("uptime"))}
        items: list[Item] = []
        cpu_sev = threshold_severity(cpu or 0, float(cfg.get("cpu_warn", 80)), float(cfg.get("cpu_crit", 95)))
        items.append(Item("cpu", "CPU", cpu_sev, f"{cpu:.0f}%" if cpu is not None else "",
                          labels={"kind": "cpu"}))

        temps = self._sensors(health, "temperature")
        facts["temperature"] = max(temps.values()) if temps else None
        volts = self._sensors(health, "voltage")
        facts["voltage"] = volts.get("voltage", next(iter(volts.values()), None)) if volts else None
        facts["dhcp_leases"] = (sum(1 for r in _rows(leases, "dhcp lease") if str(r.get("status") or "") == "bound")
                                if leases is not None else None)
        facts["cpu_severity"] = cpu_sev.label
        for sensor, t in sorted(temps.items()):
            s = threshold_severity(t, float(cfg.get("temp_warn", 65)), float(cfg.get("temp_crit", 80)))
            items.append(Item(f"temp/{sensor}", f"{sensor}", s, f"{t:.0f} C", labels={"kind": "temperature", "sensor": sensor}))

        watch = [str(p) for p in (cfg.get("interfaces") or [])]
        ignore = [str(p) for p in (cfg.get("ignore") or [])]
        up = down = flapping = 0
        rows = _rows(ifaces, "interface")
        seen = {str(r.get("name")) for r in rows}
        for gone in [n for n in self._downs if n not in seen]:
            del self._downs[gone]  # interface removed from the router
        for gone in [n for n in self._bytes if n not in seen]:
            del self._bytes[gone]
        for row in rows:
            n = str(row["name"])
            if _flag(row.get("disabled")):
                self._downs.pop(n, None)
                self._bytes.pop(n, None)
                continue
            if (watch and not any(fnmatch.fnmatch(n, p) for p in watch)) or any(fnmatch.fnmatch(n, p) for p in ignore):
                continue
            running = _flag(row.get("running"))
            flaps = self._flaps(cfg, now, n, row.get("link-downs"))
            comment = str(row.get("comment") or "")[:40]
            kind = str(row.get("type") or "")
            if not running:
                down += 1
                s, detail = Severity.parse(sev["interface_down"]), "link down"
            elif flaps >= int(cfg.get("flap_count", 3)):
                flapping += 1
                up += 1
                s = Severity.parse(sev["interface_flapping"])
                detail = f"flapping: {flaps} link-downs in {int(cfg.get('flap_window', 600)) // 60} min"
            else:
                up += 1
                s, detail = Severity.OK, "up"
            labels = {"kind": "interface", "interface": n, "type": kind}
            rates = self._rates(now, n, row.get("rx-byte"), row.get("tx-byte"))
            if rates is not None:
                labels.update(rx_bps=str(round(rates[0])), tx_bps=str(round(rates[1])))
            items.append(Item(f"if/{n}", n, s, detail + (f" ({comment})" if comment else ""), labels=labels))
        facts.update(if_up=up, if_down=down, if_flapping=flapping)

        bgp_up = bgp_down = ospf_ok = ospf_bad = 0
        for row in _rows(bgp, "bgp") if bgp is not None else []:
            if _flag(row.get("disabled")):
                continue
            n = str(row.get("name") or row.get("remote.address") or "?")
            peer = str(row.get("remote.address") or "")
            established = _flag(row.get("established")) or str(row.get("state") or "").lower() == "established"
            if established:
                bgp_up += 1
                items.append(Item(f"bgp/{n}", n, Severity.OK, "established" + (f", up {_dur(_uptime(row.get('uptime')))}" if row.get("uptime") else ""),
                                  labels={"kind": "bgp", "peer": peer, "as": str(row.get("remote.as") or "")}))
            else:
                bgp_down += 1
                state = str(row.get("state") or "not established")[:30]
                items.append(Item(f"bgp/{n}", n, Severity.parse(sev["bgp_down"]), state,
                                  labels={"kind": "bgp", "peer": peer, "as": str(row.get("remote.as") or "")}))
        for row in _rows(ospf, "ospf") if ospf is not None else []:
            rid = str(row.get("router-id") or row.get("address") or "?")
            state = str(row.get("state") or "?")
            where = str(row.get("interface") or row.get("instance") or "")
            key = f"ospf/{rid}" + (f"@{where}" if where else "")
            if state.lower() in _OSPF_FINE:
                ospf_ok += 1
                s = Severity.OK
            else:
                ospf_bad += 1
                s = Severity.parse(sev["ospf_down"])
            items.append(Item(key, rid + (f" on {where}" if where else ""), s, state,
                              labels={"kind": "ospf", "router_id": rid}))
        facts.update(bgp_up=bgp_up, bgp_down=bgp_down, ospf_ok=ospf_ok, ospf_bad=ospf_bad,
                     has_bgp=bgp is not None, has_ospf=ospf is not None)
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _sensors(health: Any, word: str) -> dict[str, float]:
        """Sensors of ``/system/health`` with ``word`` in their name -> value."""
        out: dict[str, float] = {}
        if health is None:
            return out
        if isinstance(health, dict):  # RouterOS before 7.14: {"temperature": "41", "voltage": "24"}
            pairs = [(k, v) for k, v in health.items()]
        else:  # 7.14 and later: [{"name": "temperature", "value": "41", "type": "C"}]
            pairs = [(r.get("name"), r.get("value")) for r in _rows(health, "health")]
        for k, v in pairs:
            if isinstance(k, str) and word in k and v not in (None, ""):
                n = _num(v)
                if n is not None:
                    out[k] = n
        return out

    def _flaps(self, cfg: Mapping[str, Any], now: float, name: str, counter: Any) -> int:
        """Link-down events seen within the window (the counter ``link-downs`` only grows)."""
        n = _num(counter)
        if n is None:
            return 0
        hist = self._downs.setdefault(name, deque())
        window = float(cfg.get("flap_window", 600))
        if hist and n < hist[-1][1]:
            hist.clear()  # counter reset (reboot)
        hist.append((now, int(n)))
        while len(hist) > 1 and hist[1][0] <= now - window:
            hist.popleft()
        return int(n) - hist[0][1]

    def _rates(self, now: float, name: str, rx: Any, tx: Any) -> tuple[float, float] | None:
        """Receive and transmit rate in bit/s since the last poll, from the byte counters (None on the first poll
        or after a counter reset)."""
        r, t = _num(rx), _num(tx)
        if r is None or t is None:
            self._bytes.pop(name, None)
            return None
        last = self._bytes.get(name)
        self._bytes[name] = (now, int(r), int(t))
        if last is None or now <= last[0] or r < last[1] or t < last[2]:
            return None
        dt = now - last[0]
        return 8 * (r - last[1]) / dt, 8 * (t - last[2]) / dt

    async def test(self, ctx: Context) -> str:
        s = await self._get(ctx, "/system/resource")
        if not isinstance(s, dict):
            raise ValueError("unexpected answer from RouterOS")
        return f"connected; RouterOS {str(s.get('version', '?'))[:20]} on {str(s.get('board-name', '?'))[:30]}"


def _dur(seconds: float | None) -> str:
    return fmt_age(seconds) if seconds is not None else "-"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _bps(v: str | None) -> str:
    if not v:
        return ""
    """bit/s in at most four characters: 922M, 2.4M, 10G, 512."""
    n = float(v)
    for div, suf in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1, "")):
        if n >= div or div == 1:
            q = n / div
            return (f"{q:.1f}".rstrip("0").rstrip(".") if q < 10 else f"{q:.0f}") + suf
    return ""


class HealthWidget:
    """CPU and memory meters, temperature and voltage, the counts of interfaces, routing sessions and DHCP leases,
    board, version and uptime."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "cpu" not in f:
            notice(canvas, view, "no data")
            return
        y = 0
        meters = (("cpu", f.get("cpu"), SEV_FG.get(_BY_LABEL.get(str(f.get("cpu_severity"))), C_GREEN)),
                  ("mem", f.get("mem"), SEV_FG[threshold_severity(f.get("mem") or 0, 90, None)]))
        for label, v, fg in meters:
            if v is None:
                continue
            meter_row(canvas, y, label, v / 100.0, f"{v:.0f}%", fg, 5, 4)
            y += 1
        lines: list[tuple[str, int]] = []
        t, volt = f.get("temperature"), f.get("voltage")
        env = ([f"temperature {t:.0f} C"] if t is not None else []) + ([f"{fmt_num(volt)} V"] if volt is not None else [])
        if env:
            lines.append((", ".join(env), C_WHITE))
        down, flap = f.get("if_down", 0), f.get("if_flapping", 0)
        lines.append((f"interfaces {f.get('if_up', 0)} up, {down} down" + (f", {flap} flapping" if flap else ""),
                      C_RED if down else (C_YELLOW if flap else C_GREEN)))
        if f.get("has_bgp"):
            bad = f.get("bgp_down", 0)
            lines.append((f"bgp {f.get('bgp_up', 0)} up, {bad} down", C_RED if bad else C_GREEN))
        if f.get("has_ospf"):
            bad = f.get("ospf_bad", 0)
            lines.append((f"ospf {f.get('ospf_ok', 0)} ok, {bad} not full", C_YELLOW if bad else C_GREEN))
        if f.get("dhcp_leases") is not None:
            lines.append((f"dhcp {f['dhcp_leases']} leases", C_WHITE))
        if f.get("uptime") is not None:
            lines.append((f"{f.get('board', '')} {f.get('version', '')}, up {fmt_age(f['uptime'])}".strip(), C_GREY))
        for text, fg in lines:
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, text, canvas.w, fg)
            y += 1


def _table(view: SourceView, canvas: Canvas, prefix: str, head: str, max_rows: int | None, empty: str) -> None:
    its = sorted((i for i in view.items if i.key.startswith(prefix)), key=lambda i: (-int(i.severity), i.title))
    if max_rows:
        its = its[:max_rows]
    if not its:
        notice(canvas, view, empty if view.items else "no data")
        return
    rows = []
    for i in its:
        rows.append((_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.detail, C_GREY),
                     _bps(i.labels.get("rx_bps")), _bps(i.labels.get("tx_bps"))))
    draw_table(canvas, (Column("SEV", 4, 10), Column(head, 8, 9), Column("STATE", 10, 5),
                        Column("RX", 4, 3, "r", 5), Column("TX", 4, 3, "r", 5)), rows)


def _sev_cell(i: Item) -> Cell:
    return Cell(SEV_WORD.get(i.severity, "?"), SEV_FG.get(i.severity, C_GREY), i.severity >= Severity.WARN)


class InterfacesWidget:
    """Watched interfaces, worst first. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        _table(view, canvas, "if/", "INTERFACE", self.max, "no interfaces")


class RoutingWidget:
    """BGP sessions and OSPF neighbours, worst first. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.key.startswith(("bgp/", "ospf/"))),
                     key=lambda i: (-int(i.severity), i.key))
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no routing sessions" if view.items else "no data")
            return
        rows = []
        for i in its:
            proto = "bgp" if i.key.startswith("bgp/") else "ospf"
            rows.append((_sev_cell(i), proto, Cell(i.title, C_WHITE), Cell(i.detail, C_GREY)))
        draw_table(canvas, (Column("SEV", 4, 10), Column("PROTO", 4, 5), Column("PEER", 8, 9), Column("STATE", 8, 5)), rows)


class BgpWidget:
    """BGP sessions only, down first, with the peer address and AS; the last line counts them. Options: ``max``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.key.startswith("bgp/")), key=lambda i: (-int(i.severity), i.title))
        if not its:
            f = view.facts
            notice(canvas, view, "no data" if "has_bgp" not in f else
                   "no BGP sessions" if f["has_bgp"] else "BGP is not read from this router")
            return
        stale = view.status.state.value != "fresh"
        rows = [(Cell("STALE", C_GREY, True) if stale else _sev_cell(i), Cell(i.title, C_WHITE),
                 Cell(i.detail if canvas.w >= 60 else i.detail.partition(",")[0], C_GREY),  # narrow: no uptime
                 Cell(i.labels.get("peer", ""), C_GREY), Cell(i.labels.get("as", ""), C_GREY))
                for i in its[: self.max]]
        foot = canvas.h >= 3
        draw_table(canvas.sub(0, 0, canvas.w, canvas.h - 1) if foot else canvas,
                   (Column("SEV", 5 if stale else 4, 10), Column("PEER", 8, 9, max_width=28), Column("STATE", 11, 8),
                    Column("ADDRESS", 11, 4), Column("AS", 5, 3, "r")), rows)
        if foot:
            up, down = view.facts.get("bgp_up", 0), view.facts.get("bgp_down", 0)
            fg = C_GREY if stale else (C_RED if down else C_GREEN)
            canvas.text_ellipsis(0, canvas.h - 1, f"{up} of {up + down} sessions established", canvas.w, fg, bold=fg == C_RED)


MikrotikPlugin.widgets = {"health": HealthWidget, "interfaces": InterfacesWidget, "routing": RoutingWidget,
                          "bgp": BgpWidget, "problems": ProblemsWidget, "graph": GraphWidget}

HealthWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
InterfacesWidget.size_hints = SizeHints((32, 8), (60, 16), None, "both")
RoutingWidget.size_hints = SizeHints((32, 8), (60, 12), None, "both")
BgpWidget.size_hints = SizeHints((32, 5), (60, 10), (110, 24), "both")
