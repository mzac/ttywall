"""proxmox plugin: Proxmox VE nodes, guests, storage, HA, replication, backups and quorum (docs/plugins/proxmox.md).

Read-only: only ``GET`` on a fixed allow-list of ``/api2/json`` paths (``_ALLOWED``), with an API token of a user that
has the PVEAuditor role. Whatever the cluster reports as a problem is mapped here; sizes are bytes, CPU is a fraction.
"""

from __future__ import annotations

import fnmatch
import re
import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import Column, SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, meter_row, notice, threshold_severity)

# the only paths this plugin ever asks for (a node name is a host name: no "/", never starting with ".")
_ALLOWED = (re.compile(r"^/(cluster/status|cluster/resources|cluster/ha/status/current|cluster/tasks)$"),
            re.compile(r"^/nodes/[A-Za-z0-9][A-Za-z0-9._-]*/(replication|version|apt/versions)$"),
            re.compile(r"^/nodes/[A-Za-z0-9][A-Za-z0-9._-]*/(qemu|lxc)/[0-9]{1,12}/config$"),
            re.compile(r"^/version$"))
_HA_BAD = {"error": Severity.CRIT, "fence": Severity.CRIT, "recovery": Severity.WARN}
_FG = {Severity.OK: C_GREEN, Severity.WARN: C_YELLOW, Severity.CRIT: C_RED, Severity.INFO: C_DIM}
_NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_KERNEL = re.compile(r"^(?:proxmox|pve)-kernel-(\d+(?:\.\d+)+)-(\d+)-pve(?:-signed)?$")
_ONBOOT_TTL = 600.0  # seconds a guest's onboot flag is kept
_ONBOOT_PER_POLL = 5  # new config requests per poll at most
_FAILED_WINDOW = 24 * 3600
_TOKEN = re.compile(r"^[^\s!@=]+@[^\s!@=]+![^\s!@=]+$")


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("number expected")
    return float(v)


def _rows(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise ValueError("list of objects expected")
    return data


def _match(patterns: list[str], *names: str) -> bool:
    return any(fnmatch.fnmatchcase(n.lower(), p.lower()) for p in patterns for n in names if n)


def _pending_kernel(data: Any) -> str | None:
    """The newest installed kernel version when it is newer than the running one, from ``apt/versions`` (VERIFY).

    Entries of the kernel packages carry ``RunningKernel`` (e.g. ``6.8.12-4-pve``); the package name carries the ABI
    (``proxmox-kernel-6.8.12-5-pve``). Anything unexpected means no information, never a guess.
    """
    running: tuple[int, ...] | None = None
    best: tuple[tuple[int, ...], str] | None = None
    for p in _rows(data):
        rk = str(p.get("RunningKernel") or "")
        m = re.fullmatch(r"(\d+(?:\.\d+)+)-(\d+)-pve", rk)
        if m:
            running = tuple(int(x) for x in m.group(1).split(".")) + (int(m.group(2)),)
        k = _KERNEL.match(str(p.get("Package") or ""))
        if k and p.get("OldVersion") is not None and str(p.get("CurrentState") or "Installed") == "Installed":  # OldVersion = installed (the apt/versions field set)
            v = tuple(int(x) for x in k.group(1).split(".")) + (int(k.group(2)),)
            if best is None or v > best[0]:
                best = (v, f"{k.group(1)}-{k.group(2)}-pve")
    return best[1] if best and running and best[0] > running else None


class ProxmoxPlugin(Plugin):
    api = 1
    name = "proxmox"
    title = "Proxmox VE"
    category = "servers"
    summary = "Nodes, VMs and containers, storage, HA, replication, backups and quorum of a Proxmox VE cluster."
    keywords = ("pve", "virtualization", "cluster", "vm", "lxc", "backup")
    default_interval = 30.0
    secrets = {"token_secret": "Secret (the UUID) of the API token; the token needs the PVEAuditor role"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url", "token_id"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Proxmox VE URL",
                    "description": "Any node of the cluster, e.g. https://pve1.example.net:8006 (the plugin adds /api2/json; "
                                   "a self-signed certificate: pin it with `fingerprint`)",
                    "x-ttywall": {"order": 1}},
            "token_id": {"type": "string", "title": "API token ID", "pattern": r"^[^\s!@=]+@[^\s!@=]+![^\s!@=]+$",
                         "description": "user@realm!tokenname, e.g. ttywall@pve!wall",
                         "x-ttywall": {"order": 2}},
            "expected_running": {"type": "array", "items": {"type": "string"}, "title": "Guests that must run",
                                 "description": "One per line, VM ID or name pattern (* and ? allowed). A stopped guest "
                                                "that matches, or that HA wants started, is a problem",
                                 "x-ttywall": {"order": 3}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored",
                       "description": "One per line, patterns of guest names/IDs, storages and nodes that are never a problem",
                       "x-ttywall": {"order": 4, "advanced": True}},
            "storage_warn": {"type": "number", "default": 85, "minimum": 1, "maximum": 100, "title": "Storage warning",
                             "x-ttywall": {"order": 5, "unit": "%", "advanced": True}},
            "storage_crit": {"type": "number", "default": 95, "minimum": 1, "maximum": 100, "title": "Storage critical",
                             "x-ttywall": {"order": 6, "unit": "%", "advanced": True}},
            "mem_warn": {"type": "number", "default": 90, "minimum": 1, "maximum": 100, "title": "Node memory warning",
                         "x-ttywall": {"order": 7, "unit": "%", "advanced": True}},
            "backups": {"type": "boolean", "default": True, "title": "Backups",
                        "description": "Offer the newest good vzdump backup of every node to the backups widget; a failed run is a warning",
                        "x-ttywall": {"order": 8, "advanced": True}},
            "replication": {"type": "boolean", "default": True, "title": "Replication",
                            "description": "A replication job with failures is a warning (one extra request per online node)",
                            "x-ttywall": {"order": 9, "advanced": True}},
            "onboot": {"type": "boolean", "default": True, "title": "Start at boot",
                       "description": "A stopped guest set to start at boot is a warning (reads the config of stopped guests: "
                                      "at most 5 requests per poll, kept 10 minutes)",
                       "x-ttywall": {"order": 10, "advanced": True}},
            "failed_tasks": {"type": "boolean", "default": True, "title": "Failed tasks",
                             "description": "Tasks other than backups that failed in the last 24 hours are a warning per node",
                             "x-ttywall": {"order": 11, "advanced": True}},
            "pending_reboot": {"type": "boolean", "default": False, "title": "Pending kernel reboot",
                               "description": "Info when a newer kernel than the running one is installed (one extra request "
                                              "per online node; needs Sys.Audit on /nodes)",
                               "x-ttywall": {"order": 12, "advanced": True}},
        },
    }

    async def _get(self, ctx: Context, path: str) -> Any:
        if not any(p.match(path) for p in _ALLOWED):
            raise ValueError(f"path not on the allow-list: {path}")  # a programming error, never a request
        token = str(ctx.config.get("token_id") or "")
        if not _TOKEN.match(token):
            raise ValueError("token_id must look like user@realm!tokenname")
        secret = ctx.secret("token_secret", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        headers = {"Accept": "application/json", "Authorization": f"PVEAPIToken={token}={secret}"}
        async with ctx.http().get(f"{base}/api2/json{path}", headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Proxmox VE rejected the API token (HTTP {r.status}); check the token ID, its secret and "
                                "that it has the PVEAuditor role (and privilege separation matches)")
            if r.status != 200:
                raise ConnectionError(f"Proxmox VE answered HTTP {r.status} for {path}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"Proxmox VE answered non-JSON for {path}") from None
        if not isinstance(body, dict) or "data" not in body:
            raise ValueError(f"unexpected answer from Proxmox VE for {path}")
        return body["data"]

    async def poll(self, ctx: Context) -> Snapshot:
        status = await self._get(ctx, "/cluster/status")
        resources = await self._get(ctx, "/cluster/resources")
        try:
            ha = await self._get(ctx, "/cluster/ha/status/current")
        except ConnectionError:
            ha = None  # HA not configured on some versions answers 5xx; no HA means no HA problems
        want_tasks = ctx.config.get("backups", True) or ctx.config.get("failed_tasks", True)
        tasks = await self._get(ctx, "/cluster/tasks") if want_tasks else []
        res_rows = _rows(resources)
        repl: dict[str, Any] = {}
        if ctx.config.get("replication", True):
            for r in res_rows:
                if r.get("type") == "node" and r.get("status") == "online" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", str(r.get("node", ""))):
                    repl[str(r["node"])] = await self._get(ctx, f"/nodes/{r['node']}/replication")
        onboot = await self._onboot(ctx, res_rows) if ctx.config.get("onboot", True) else {}
        reboot: dict[str, str] = {}
        if ctx.config.get("pending_reboot", False):
            for r in res_rows:
                if r.get("type") == "node" and r.get("status") == "online" and _NODE.fullmatch(str(r.get("node", ""))):
                    try:
                        found = _pending_kernel(await self._get(ctx, f"/nodes/{r['node']}/apt/versions"))
                    except (ConnectionError, ValueError, AuthError):
                        continue  # no permission or not offered by this version: no info, never an error
                    if found:
                        reboot[str(r["node"])] = found
        try:
            return self._build(ctx.config, _rows(status), res_rows, None if ha is None else _rows(ha), _rows(tasks), repl,
                               onboot=onboot, reboot=reboot, now=time.time())
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"unexpected answer from Proxmox VE ({type(e).__name__})") from None

    async def _onboot(self, ctx: Context, resources: list[dict[str, Any]]) -> dict[str, bool]:
        """vmid -> onboot for the stopped guests (the cluster list lacks it). Cached, a few requests per poll."""
        cache: dict[str, tuple[float, bool]] = self.__dict__.setdefault("_onboot_cache", {})
        now = time.monotonic()
        out: dict[str, bool] = {}
        budget = _ONBOOT_PER_POLL
        stopped = [r for r in resources if r.get("type") in ("qemu", "lxc") and not r.get("template")
                   and r.get("status") != "running"]
        for r in stopped:
            vmid, node = str(r.get("vmid", "")), str(r.get("node", ""))
            if not vmid.isdigit() or not _NODE.fullmatch(node):
                continue
            hit = cache.get(vmid)
            if hit and now - hit[0] < _ONBOOT_TTL:
                out[vmid] = hit[1]
                continue
            if budget <= 0:
                if hit:
                    out[vmid] = hit[1]  # due for a refresh but over this poll's budget: keep the old answer (no flapping)
                continue
            budget -= 1
            try:
                cfg = await self._get(ctx, f"/nodes/{node}/{r['type']}/{vmid}/config")
            except (ConnectionError, AuthError, ValueError):
                # one guest's config unreadable (moved, permission): keep what we knew, do not ask again for a while
                val = hit[1] if hit else False
            else:
                val = isinstance(cfg, dict) and str(cfg.get("onboot")) in ("1", "True", "true")
            cache[vmid] = (now, val)
            out[vmid] = val
        live = {str(r.get("vmid")) for r in stopped}
        for k in [k for k in cache if k not in live]:
            del cache[k]  # a guest that runs again or is gone is forgotten
        return out

    def _build(self, cfg: Mapping[str, Any], status: list, resources: list, ha: list | None, tasks: list,
               repl: Mapping[str, Any], onboot: Mapping[str, bool] | None = None, reboot: Mapping[str, str] | None = None,
               now: float | None = None) -> Snapshot:
        ignore = [str(x) for x in cfg.get("ignore") or []]
        expect = [str(x) for x in cfg.get("expected_running") or []]
        st_warn, st_crit = float(cfg.get("storage_warn", 85)), float(cfg.get("storage_crit", 95))
        mem_warn = float(cfg.get("mem_warn", 90))
        items: list[Item] = []

        # cluster: quorum (a standalone node has no "cluster" entry)
        cluster = next((s for s in status if s.get("type") == "cluster"), None)
        quorate = None
        if cluster is not None:
            quorate = bool(_num(cluster.get("quorate")))
            items.append(Item("cluster", str(cluster.get("name") or "cluster"), Severity.OK if quorate else Severity.CRIT,
                              "quorate" if quorate else "no quorum: the cluster is read-only",
                              labels={"kind": "cluster"}))

        nodes: list[dict[str, Any]] = []
        for r in (x for x in resources if x.get("type") == "node"):
            n = str(r["node"])
            online = r.get("status") == "online"
            cpu, mem, maxmem = _num(r.get("cpu")), _num(r.get("mem")), _num(r.get("maxmem"))
            memp = 100.0 * mem / maxmem if mem is not None and maxmem else None
            nodes.append({"node": n, "online": online, "cpu": None if cpu is None else cpu * 100.0, "mem": memp,
                          "uptime": _num(r.get("uptime")), "maxcpu": _num(r.get("maxcpu"))})
            if _match(ignore, n):
                continue
            if not online:
                items.append(Item(f"node/{n}", n, Severity.CRIT, "node offline", labels={"kind": "node", "node": n}))
            elif memp is not None and memp >= mem_warn:
                items.append(Item(f"node/{n}", n, Severity.WARN, f"memory {memp:.0f}%", labels={"kind": "node", "node": n}))
            else:
                items.append(Item(f"node/{n}", n, Severity.OK, "online", labels={"kind": "node", "node": n}))

        # HA: the guests HA wants started, and its own problems
        ha_started: set[str] = set()
        for h in ha or []:
            if h.get("type") != "service":
                continue
            sid = str(h.get("sid") or h.get("id") or "").replace("service:", "")  # "vm:100"
            if str(h.get("request_state") or h.get("state")) == "started" and ":" in sid:
                ha_started.add(sid.split(":", 1)[1])
            state = str(h.get("state") or "")
            sev = _HA_BAD.get(state)
            if sev is not None and not _match(ignore, sid.split(":")[-1]):
                items.append(Item(f"ha/{sid}", f"HA {sid}", sev, f"HA state {state}" + (f" on {h['node']}" if h.get("node") else ""),
                                  labels={"kind": "ha", "sid": sid}))
        for h in ha or []:
            if h.get("type") == "lrm" and "dead" in str(h.get("status") or ""):
                n = str(h.get("node") or h.get("id") or "?")
                if not _match(ignore, n):
                    items.append(Item(f"ha/lrm/{n}", f"HA agent {n}", Severity.WARN, "HA local resource manager not answering",
                                      labels={"kind": "ha", "node": n}))

        guests: list[dict[str, Any]] = []
        for r in (x for x in resources if x.get("type") in ("qemu", "lxc")):
            if r.get("template"):
                continue
            vmid, name, kind = str(r.get("vmid", "")), str(r.get("name") or r.get("vmid") or "?")[:40], str(r["type"])
            running = r.get("status") == "running"
            must = vmid in ha_started or _match(expect, vmid, name)
            guests.append({"vmid": vmid, "name": name, "kind": kind, "node": str(r.get("node") or ""), "running": running,
                           "must": must, "cpu": None if _num(r.get("cpu")) is None else _num(r.get("cpu")) * 100.0,  # type: ignore[operator]
                           "uptime": _num(r.get("uptime"))})
            if not running and must and not _match(ignore, vmid, name):
                items.append(Item(f"guest/{vmid}", f"{name} ({vmid})", Severity.CRIT if _match(expect, vmid, name) else Severity.WARN,
                                  f"{r.get('status') or 'not running'}, expected running",
                                  labels={"kind": "guest", "vmid": vmid, "node": str(r.get("node") or "")}))
            elif not running and not must and (onboot or {}).get(vmid) and not _match(ignore, vmid, name):
                items.append(Item(f"guest/{vmid}", f"{name} ({vmid})", Severity.WARN,
                                  f"{r.get('status') or 'not running'}, set to start at boot",
                                  labels={"kind": "guest", "vmid": vmid, "node": str(r.get("node") or "")}))

        # storage: shared storage is listed once per node by the API; count it once
        # an offline node reports its storage as "unknown": the node is the problem, not each of its storages
        offline = {n["node"] for n in nodes if not n["online"]}
        st_rows = [x for x in resources if x.get("type") == "storage"]
        # shared storage is listed once per node: take an online node's entry, a not-available one first (stable sort)
        st_rows.sort(key=lambda x: (str(x.get("node")) in offline, x.get("status") in (None, "available")))
        stores: list[dict[str, Any]] = []
        seen: set[str] = set()
        for r in st_rows:
            sid = str(r.get("storage") or "?")
            if r.get("shared") and sid in seen:
                continue
            seen.add(sid)
            disk, maxdisk = _num(r.get("disk")), _num(r.get("maxdisk"))
            pct = 100.0 * disk / maxdisk if disk is not None and maxdisk else None
            where = "" if r.get("shared") else f"{r.get('node')}/"
            avail = r.get("status") in (None, "available")
            stores.append({"name": f"{where}{sid}", "pct": pct, "used": disk, "size": maxdisk, "available": avail,
                           "sev": None if pct is None else threshold_severity(pct, st_warn, st_crit).value})
            if _match(ignore, sid):
                continue
            key = f"storage/{where}{sid}"
            if not avail and str(r.get("node")) in offline:
                continue  # the node's own item is crit already
            if not avail:
                items.append(Item(key, f"{where}{sid}", Severity.CRIT, f"storage {r.get('status')}" + (f" on {r.get('node')}" if r.get("shared") else ""), labels={"kind": "storage", "storage": sid}))
            elif pct is not None:
                sev = threshold_severity(pct, st_warn, st_crit)
                items.append(Item(key, f"{where}{sid}", sev, f"{pct:.0f}% used", labels={"kind": "storage", "storage": sid}))

        # replication jobs with failures
        for node, jobs in sorted(repl.items()):
            for j in _rows(jobs):
                fails = int(_num(j.get("fail_count")) or 0)
                if fails > 0 or j.get("error"):
                    jid = str(j.get("id") or "?")
                    items.append(Item(f"replication/{jid}", f"replication {jid}", Severity.WARN,
                                      f"{fails} failed run(s) on {node}" + (f": {str(j['error'])[:80]}" if j.get("error") else ""),
                                      labels={"kind": "replication", "node": node, "job": jid}))

        # backups (vzdump tasks): the newest good one per node, a failed newest run is a warning
        if cfg.get("backups", True):
            by_node: dict[str, list[dict[str, Any]]] = {}
            for t in tasks:
                if t.get("type") == "vzdump" and t.get("node") and _num(t.get("starttime")) is not None:
                    by_node.setdefault(str(t["node"]), []).append(t)
            for node, ts in sorted(by_node.items()):
                ts.sort(key=lambda t: float(t["starttime"]))
                done = [t for t in ts if t.get("status") is not None and _num(t.get("endtime")) is not None]
                good = [t for t in done if str(t["status"]) == "OK" or str(t["status"]).startswith("WARNINGS")]
                last_ok = float(good[-1]["endtime"]) if good else None
                bad = bool(done) and done[-1] not in good
                if _match(ignore, node):
                    continue
                items.append(Item(f"backup/{node}", f"{node} backup", Severity.WARN if bad else Severity.OK,
                                  f"last run failed: {str(done[-1]['status'])[:60]}" if bad else "ok",
                                  labels={"kind": "backup", "node": node, "backup": f"{node} vzdump",
                                          "backup_last_ok": f"{last_ok:.0f}" if last_ok else ""}))

        # failed tasks (not vzdump: the backup item covers it) that ended in the last 24 h, one item per node
        if cfg.get("failed_tasks", True) and now is not None:
            failed: dict[str, list[str]] = {}
            for t in tasks:
                end, st = _num(t.get("endtime")), str(t.get("status") or "")
                if (t.get("type") != "vzdump" and t.get("node") and end is not None and now - _FAILED_WINDOW <= end <= now + 60
                        and st and st != "OK" and not st.startswith("WARNINGS") and st != "running"):
                    failed.setdefault(str(t["node"]), []).append(str(t.get("type") or "task"))
            for node, kinds in sorted(failed.items()):
                if _match(ignore, node):
                    continue
                uniq = ", ".join(sorted(set(kinds))[:4])
                items.append(Item(f"tasks/{node}", f"{node} tasks", Severity.WARN,
                                  f"{len(kinds)} failed task(s) in 24 h: {uniq}"[:100],
                                  labels={"kind": "tasks", "node": node}))

        # a kernel newer than the running one is installed (VERIFY against a real cluster)
        for node, ver in sorted((reboot or {}).items()):
            if not _match(ignore, node):
                items.append(Item(f"reboot/{node}", f"{node} kernel", Severity.INFO, f"reboot pending, kernel {ver} installed",
                                  labels={"kind": "reboot", "node": node}))

        running = [g for g in guests if g["running"]]
        facts = {"nodes": nodes, "guests": guests, "storage": stores, "quorate": quorate,
                 "nodes_online": sum(1 for n in nodes if n["online"]), "nodes_total": len(nodes),
                 "guests_running": len(running), "guests_total": len(guests),
                 "vms_running": sum(1 for g in running if g["kind"] == "qemu"),
                 "cts_running": sum(1 for g in running if g["kind"] == "lxc")}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        d = await self._get(ctx, "/version")
        if not isinstance(d, dict):
            raise ValueError("unexpected answer from Proxmox VE")
        return f"connected; Proxmox VE {str(d.get('version', '?'))[:20]}"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _store_fg(s: Mapping[str, Any]) -> int:
    """Colour of a storage's percentage: the source's own thresholds (fact ``sev``), else 85/95."""
    sev = s.get("sev")
    if isinstance(sev, int) and not isinstance(sev, bool):
        try:
            return _FG.get(Severity(sev), C_WHITE)
        except ValueError:
            pass
    return _FG[threshold_severity(s["pct"], 85, 95)]


def _list(view: SourceView, key: str) -> list[dict[str, Any]] | None:
    v = view.facts.get(key)
    return v if isinstance(v, list) else None


class SummaryWidget:
    """Quorum, nodes online, guests running and the fullest storage."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "nodes_total" not in f:
            notice(canvas, view, "no data")
            return
        lines: list[tuple[str, int, bool]] = []
        q = f.get("quorate")
        if q is not None:
            lines.append(("quorum ok" if q else "NO QUORUM", C_GREEN if q else C_RED, not q))
        no, nt = f["nodes_online"], f["nodes_total"]
        lines.append((f"nodes  {no}/{nt} online", C_GREEN if no == nt else C_RED, no != nt))
        lines.append((f"guests {f['guests_running']}/{f['guests_total']} running ({f['vms_running']} VM, {f['cts_running']} CT)", C_WHITE, False))
        st = [s for s in _list(view, "storage") or [] if s.get("pct") is not None]
        if st:
            top = max(st, key=lambda s: s["pct"])
            lines.append((f"storage {top['name']} {top['pct']:.0f}%", _store_fg(top), False))
        for y, (t, fg, b) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, t, canvas.w, fg, bold=b)


class NodesWidget:
    """One row per node: state, CPU and memory meters, uptime."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        nodes = _list(view, "nodes")
        if not nodes:
            notice(canvas, view, "no data")
            return
        rows = []
        for n in sorted(nodes, key=lambda n: n["node"]):
            if not n["online"]:
                rows.append((Cell(n["node"], C_WHITE), Cell("OFFLINE", C_RED, True), "", "", ""))
                continue
            cpu, mem = n.get("cpu"), n.get("mem")
            rows.append((Cell(n["node"], C_WHITE), Cell("online", C_GREEN),
                         Cell("-" if cpu is None else f"{cpu:.0f}%", _FG[threshold_severity(cpu or 0, 80, 95)]),
                         Cell("-" if mem is None else f"{mem:.0f}%", _FG[threshold_severity(mem or 0, 85, 95)]),
                         fmt_age(n["uptime"]) if n.get("uptime") else "-"))
        draw_table(canvas, (Column("NODE", 4, 10), Column("STATE", 5, 8), Column("CPU", 3, 6, "r"),
                            Column("MEM", 3, 5, "r"), Column("UP", 2, 4, "r")), rows)


class GuestsWidget:
    """VMs and containers: the ones not running first. Options: ``max``, ``all`` (also list running guests)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.all = bool(o.get("all"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        guests = _list(view, "guests")
        if guests is None:
            notice(canvas, view, "no data")
            return
        shown = [g for g in guests if self.all or not g["running"]]
        shown.sort(key=lambda g: (g["running"], not g["must"], g["name"]))
        if self.max:
            shown = shown[: self.max]
        if not shown:
            notice(canvas, view, f"all {len(guests)} guests running")
            return
        rows = []
        for g in shown:
            word, fg = ("running", C_GREEN) if g["running"] else (("DOWN", C_RED) if g["must"] else ("stopped", C_GREY))
            rows.append((Cell(g["vmid"], C_GREY), Cell(g["name"], C_WHITE), Cell("VM" if g["kind"] == "qemu" else "CT", C_DIM),
                         g["node"], Cell(word, fg, fg == C_RED)))
        draw_table(canvas, (Column("ID", 3, 8), Column("NAME", 6, 9), Column("T", 2, 2), Column("NODE", 4, 5),
                            Column("STATE", 5, 10)), rows)


class StorageWidget:
    """One meter per storage, fullest first. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        st = _list(view, "storage")
        if not st:
            notice(canvas, view, "no data")
            return
        st = sorted(st, key=lambda s: -(s["pct"] if s.get("pct") is not None else -1))
        if self.max:
            st = st[: self.max]
        nw = min(14, max(len(s["name"]) for s in st))
        for y, s in enumerate(st[: canvas.h]):
            if not s.get("available"):
                meter_row(canvas, y, s["name"], 0.0, "n/a", C_RED, nw, 4)
            elif s.get("pct") is None:
                meter_row(canvas, y, s["name"], 0.0, "-", C_GREY, nw, 4)
            else:
                meter_row(canvas, y, s["name"], s["pct"] / 100.0, f"{s['pct']:.0f}%", _store_fg(s), nw, 4)


ProxmoxPlugin.widgets = {"summary": SummaryWidget, "nodes": NodesWidget, "guests": GuestsWidget,
                         "storage": StorageWidget, "problems": ProblemsWidget}

SummaryWidget.size_hints = SizeHints((28, 4), (44, 5), (80, 8), "both")
NodesWidget.size_hints = SizeHints((32, 4), (60, 8), None, "both")
GuestsWidget.size_hints = SizeHints((36, 6), (70, 14), None, "both")
StorageWidget.size_hints = SizeHints((28, 3), (50, 8), None, "both")
