"""longhorn plugin: Longhorn volumes, nodes and backups from the Kubernetes API (docs/plugins/longhorn.md).

Read-only: only ``GET`` requests, to a closed list of list URLs of the ``longhorn.io/v1beta2`` custom resources
(``volumes``, ``nodes``, ``engines`` for rebuild progress, ``backups`` and ``backupvolumes``) in one namespace.
It never touches Secrets and never changes a volume, replica, backup or setting. The connection is the one of the
``kubernetes`` plugin (the ServiceAccount in a cluster, or a kubeconfig, or an API server URL with a token).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView
from ttywall.plugin_api import TermProfile
import ttywall.plugins.kubernetes as K
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, fmt_num, meter_row, notice, read_capped,
                                     read_since, write_since)
from ttywall.plugin_api import Column

API = "/apis/longhorn.io/v1beta2"
KINDS = ("volumes", "nodes", "engines", "backups", "backupvolumes")
NAMESPACE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_BODY = 16 * 1024 * 1024
PAGE = 500
MAX_PAGES = 20
MAX_LISTED = 300
BACKUP_EVERY = 300.0  # backups change slowly and their lists grow with retention: read them at most every 5 min
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"volume_faulted": "crit", "volume_degraded": "warn", "node_down": "crit",
                     "disk_unschedulable": "warn", "disk_full": "warn", "disk_critical": "crit",
                     "backup_failed": "warn"}


def parse_ts(v: Any) -> float | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.strip()).timestamp()
    except ValueError:
        return None


def _int(v: Any) -> int | None:
    try:
        n = int(str(v))
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def fmt_bytes(n: float) -> str:
    v = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(v) < 1024 or unit == "TiB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}".replace(".0 ", " ")
        v /= 1024
    return f"{v:.1f} TiB"


def _cond(conds: Any, typ: str) -> Mapping[str, Any] | None:
    if isinstance(conds, list):
        return next((c for c in conds if isinstance(c, dict) and c.get("type") == typ), None)
    if isinstance(conds, dict):  # some versions key the conditions by type
        c = conds.get(typ)
        return c if isinstance(c, dict) else None
    return None


class LonghornPlugin(Plugin):
    api = 1
    name = "longhorn"
    title = "Longhorn"
    category = "containers"
    summary = "Longhorn volumes (health, rebuilds), nodes and disks, and backups, from the Kubernetes API."
    keywords = ("longhorn", "kubernetes", "volumes", "storage", "backup", "replicas", "rebuild")
    default_interval = 30.0
    secrets = {"token": "Bearer token (only with api_server; in a cluster the ServiceAccount token is used)",
               "kubeconfig_data": "Pasted kubeconfig (YAML; replaces the in-cluster default)"}
    secrets_multiline = ("kubeconfig_data",)
    context_secret = "kubeconfig_data"
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "kubeconfig": {"type": "string", "title": "Kubeconfig file",
                           "description": "Path of a kubeconfig file on the server; or paste one above",
                           "x-ttywall": {"order": 1, "group": "Connection"}},
            "context": {"type": "string", "title": "Kubeconfig context",
                        "description": "Of the pasted kubeconfig or the file; empty: its current-context",
                        "x-ttywall": {"order": 2, "group": "Connection"}},
            "api_server": {"type": "string", "format": "uri", "title": "API server URL",
                           "description": "https://host:6443; needs the token secret. Empty: in-cluster",
                           "x-ttywall": {"order": 3, "group": "Connection"}},
            "namespace": {"type": "string", "default": "longhorn-system", "pattern": NAMESPACE.pattern,
                          "title": "Longhorn namespace", "x-ttywall": {"order": 4, "group": "Scope"}},
            "ignore_volumes": {"type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 100,
                               "title": "Ignore volumes",
                               "description": "Patterns (* and ?) of the volume name or of namespace/pvc-name: not "
                                              "published, so never a problem",
                               "x-ttywall": {"order": 5, "group": "Scope"}},
            "degraded_after": {"type": "integer", "minimum": 0, "default": 600, "title": "Degraded after",
                               "description": "Seconds a volume may be degraded (a rebuild is normal) before it "
                                              "is a problem; until then it is info with the rebuild progress",
                               "x-ttywall": {"order": 6, "group": "Problems", "unit": "s"}},
            "warn_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 85,
                           "title": "Disk warning at (%)", "x-ttywall": {"order": 7, "group": "Problems"}},
            "crit_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 95,
                           "title": "Disk critical at (%)", "x-ttywall": {"order": 8, "group": "Problems"}},
            "backups": {"type": "boolean", "default": True, "title": "Read backups",
                        "description": "The newest backup of each volume: offered to the core backups box (late "
                                       "ones are judged by problems.backups); a failed one is a warning",
                        "x-ttywall": {"order": 9, "group": "Scope"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d} for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 10, "group": "Problems", "advanced": True}},
        },
    }

    @staticmethod
    def contexts(text: str) -> tuple[list[str], str | None]:
        return K.kubeconfig_contexts(text)

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        K.KubernetesPlugin.check_secret(name, text, config)

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        w, c = options.get("warn_usage", 85), options.get("crit_usage", 95)
        if isinstance(w, (int, float)) and isinstance(c, (int, float)) and w > c:
            return ["warn_usage"], "the warning level must not be above the critical level"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._since: dict[str, tuple[Severity, float]] = {}
        self._since_saved: dict[str, Any] = {}
        self._loaded = False
        self._tmp: list[str] = []
        self._backup_cache: tuple[float, list[dict[str, Any]] | None, list[dict[str, Any]] | None] | None = None

    # ---- connection and requests ---------------------------------------------------------------------------

    def _endpoint(self, ctx: Context) -> K.Endpoint:
        cfg = ctx.config
        if cfg.get("kubeconfig"):
            return K.load_kubeconfig(str(cfg["kubeconfig"]), cfg.get("context"), self._tmp)
        pasted = ctx.secret("kubeconfig_data")
        if pasted:
            return K.parse_kubeconfig(pasted, cfg.get("context"), self._tmp, None)
        if cfg.get("api_server"):
            ctx.secret("token", required=True)
            return K.Endpoint(str(cfg["api_server"]).rstrip("/"), lambda: ctx.secret("token", required=True) or "",
                              cfg.get("ca_file"))
        host, port = os.environ.get("KUBERNETES_SERVICE_HOST"), os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        sa = K.SA_DIR
        if not host or not Path(sa, "token").exists():
            raise ValueError("not running in a cluster: paste a kubeconfig or set 'api_server' (+ token)")
        if ":" in host:
            host = f"[{host}]"
        return K.Endpoint(f"https://{host}:{port}", lambda: Path(f"{sa}/token").read_text().strip(),
                          cfg.get("ca_file") or (f"{sa}/ca.crt" if Path(sa, "ca.crt").exists() else None))

    def _cleanup(self) -> None:
        for d in self._tmp:
            for f in Path(d).glob("*"):
                f.unlink(missing_ok=True)
            Path(d).rmdir()
        self._tmp.clear()

    async def _list(self, ctx: Context, ep: K.Endpoint, kind: str, optional: bool = False) -> list[dict[str, Any]] | None:
        """All objects of one Longhorn kind. ``None`` when ``optional`` and the API says 403 or 404."""
        if kind not in KINDS:  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        ns = str(ctx.config.get("namespace") or "longhorn-system")
        if not NAMESPACE.match(ns):
            raise ValueError("invalid namespace")
        url = f"{ep.base}{API}/namespaces/{ns}/{kind}"
        session = ctx.http(**ep.http_options())
        out: list[dict[str, Any]] = []
        token = ""
        for _ in range(MAX_PAGES):
            params = {"limit": str(PAGE), **({"continue": token} if token else {})}
            async with session.get(url, params=params, headers={**ep.headers(), "Accept": "application/json"},
                                   allow_redirects=False) as r:
                if r.status in (401, 403):
                    if optional and r.status == 403:
                        return None
                    raise AuthError(f"{kind}: HTTP {r.status} (check the ClusterRole for longhorn.io)")
                if r.status == 404:
                    if optional:
                        return None
                    raise ValueError(f"{kind}: not found: is Longhorn (longhorn.io/v1beta2) installed in "
                                     f"namespace {ns}?")
                if r.status != 200:
                    raise ConnectionError(f"API server answered HTTP {r.status} for {kind}")
                raw = await read_capped(r, MAX_BODY, f"the {kind} list")
            try:
                body = json.loads(raw)
            except ValueError:
                raise ValueError(f"the API server answered non-JSON for {kind}") from None
            items = body.get("items") if isinstance(body, dict) else None
            if not isinstance(items, list):
                raise ValueError(f"unexpected {kind} answer from the API server")
            out += [o for o in items if isinstance(o, dict)]
            token = str(((body.get("metadata") or {}).get("continue")) or "")
            if not token:
                break
        return out

    async def test(self, ctx: Context) -> str:
        try:
            ep = self._endpoint(ctx)
            vols = await self._list(ctx, ep, "volumes")
            nodes = await self._list(ctx, ep, "nodes")
            return f"connected; {len(vols or [])} volumes, {len(nodes or [])} nodes"
        finally:
            self._cleanup()

    # ---- poll ----------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        try:
            ep = self._endpoint(ctx)
            vols = await self._list(ctx, ep, "volumes") or []
            nodes = await self._list(ctx, ep, "nodes") or []
            engines = await self._list(ctx, ep, "engines", optional=True)
            backups = bvols = None
            if ctx.config.get("backups", True):
                now = self._now()
                cached = self._backup_cache
                if cached and 0 <= now - cached[0] < BACKUP_EVERY:
                    backups, bvols = cached[1], cached[2]
                else:
                    backups = await self._list(ctx, ep, "backups", optional=True)
                    bvols = await self._list(ctx, ep, "backupvolumes", optional=True)
                    self._backup_cache = (now, backups, bvols)
            else:
                self._backup_cache = None
        finally:
            self._cleanup()
        return self.evaluate(ctx, vols, nodes, engines, backups, bvols)

    def evaluate(self, ctx: Context, vols: list[dict[str, Any]], nodes: list[dict[str, Any]],
                 engines: list[dict[str, Any]] | None, backups: list[dict[str, Any]] | None,
                 bvols: list[dict[str, Any]] | None) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        if not self._loaded:
            self._since, self._since_saved, self._loaded = read_since(ctx), {}, True
        ignore = [str(p) for p in cfg.get("ignore_volumes") or []]
        degraded_after = float(cfg.get("degraded_after", 600))
        warn_use, crit_use = float(cfg.get("warn_usage", 85)), float(cfg.get("crit_usage", 95))
        items: list[Item] = []
        facts: dict[str, Any] = {}

        # rebuild progress per volume, from the engines (0..100), only where a replica is rebuilding
        progress: dict[str, float] = {}
        for e in engines or []:
            vn = str((e.get("spec") or {}).get("volumeName") or "")
            rs = (e.get("status") or {}).get("rebuildStatus")
            if not vn or not isinstance(rs, dict):
                continue
            vals = [float(v["progress"]) for v in rs.values()
                    if isinstance(v, dict) and isinstance(v.get("progress"), (int, float))
                    and not isinstance(v.get("progress"), bool) and v.get("state") != "complete"]
            if vals:
                progress[vn] = max(0.0, min(100.0, min(vals), progress.get(vn, 100.0)))

        seen: set[str] = set()
        rows: list[dict[str, Any]] = []
        known: dict[str, str] = {}  # volume name -> display name
        counts = {"healthy": 0, "degraded": 0, "faulted": 0, "detached": 0}
        for v in vols:
            md, spec, st = v.get("metadata") or {}, v.get("spec") or {}, v.get("status") or {}
            name = str(md.get("name") or "")
            if not name:
                continue
            ks = st.get("kubernetesStatus") or {}
            pvc = str(ks.get("pvcName") or "")
            pns = str(ks.get("namespace") or "")
            full = f"{pns}/{pvc}" if pvc and pns else pvc
            if any(fnmatch.fnmatchcase(x, p) for p in ignore for x in (name, full) if x):
                continue
            title = full or name
            known[name] = title
            state, rob = str(st.get("state") or "").lower(), str(st.get("robustness") or "").lower()
            size = _int(spec.get("size") or st.get("size"))
            replicas = _int(spec.get("numberOfReplicas"))
            key = f"volume/{name}"
            seen.add(key)
            prog = progress.get(name)
            level, detail, since = Severity.OK, f"{state or 'unknown'}, {rob or 'unknown'}", None
            if rob == "faulted":
                level, detail = Severity.parse(sev["volume_faulted"]), "faulted: no healthy replica"
                counts["faulted"] += 1
            elif rob == "degraded":
                counts["degraded"] += 1
                prev = self._since.get(key)
                since = prev[1] if prev else now
                self._since[key] = (Severity.WARN, since)
                age = max(0.0, now - since)
                rebuild = f", rebuilding {prog:.0f}%" if prog is not None else ""
                level = Severity.parse(sev["volume_degraded"]) if age >= degraded_after else Severity.INFO
                detail = f"degraded for {fmt_age(age)}{rebuild}"
            elif rob == "healthy":
                counts["healthy"] += 1
            if rob != "degraded":
                self._since.pop(key, None)
            if state == "detached":
                counts["detached"] += 1
            items.append(Item(key, title, level, detail, since if level is not Severity.OK else None,
                              labels={"kind": "volume", "volume": name}))
            rows.append({"name": title, "volume": name, "state": state, "robustness": rob, "size": size,
                         "replicas": replicas, "rebuild": prog, "node": str(st.get("currentNodeID") or ""),
                         "level": level.name.lower()})
        for k in [k for k in self._since if k.startswith("volume/") and k not in seen]:
            del self._since[k]
        rows.sort(key=lambda r: ({"crit": 0, "warn": 1, "info": 2}.get(r["level"], 3), r["name"]))
        facts.update(volumes=rows[:MAX_LISTED], volume_count=len(rows), volumes_healthy=counts["healthy"],
                     volumes_degraded=counts["degraded"], volumes_faulted=counts["faulted"],
                     volumes_detached=counts["detached"], volumes_rebuilding=sum(1 for n in progress if n in known))

        node_rows: list[dict[str, Any]] = []
        for n in nodes:
            md, spec, st = n.get("metadata") or {}, n.get("spec") or {}, n.get("status") or {}
            name = str(md.get("name") or "")
            if not name:
                continue
            ready = _cond(st.get("conditions"), "Ready")
            is_ready = ready is None or str(ready.get("status")) == "True"
            worst, total, avail, notes = Severity.OK, 0, 0, []
            if not is_ready:
                worst = Severity.parse(sev["node_down"])
                notes.append("not ready")
                items.append(Item(f"node/{name}", name, worst, "not ready: " + str((ready or {}).get("reason") or "")[:60].strip(": "),
                                  labels={"kind": "node", "node": name}))
            disks = st.get("diskStatus") if isinstance(st.get("diskStatus"), dict) else {}
            sdisks = spec.get("disks") if isinstance(spec.get("disks"), dict) else {}
            for dname, d in sorted(disks.items()):
                if not isinstance(d, dict):
                    continue
                mx, av = _int(d.get("storageMaximum")), _int(d.get("storageAvailable"))
                allowed = (sdisks.get(dname) or {}).get("allowScheduling", True) and spec.get("allowScheduling", True)
                dl, why = Severity.OK, ""
                if mx and av is not None:
                    total += mx
                    avail += av
                    pct = 100.0 * (mx - av) / mx
                    if pct >= crit_use:
                        dl, why = Severity.parse(sev["disk_critical"]), f"{pct:.0f}% full"
                    elif pct >= warn_use:
                        dl, why = Severity.parse(sev["disk_full"]), f"{pct:.0f}% full"
                sched = _cond(d.get("conditions"), "Schedulable")
                if allowed and sched is not None and str(sched.get("status")) == "False":
                    u = Severity.parse(sev["disk_unschedulable"])
                    reason = str(sched.get("reason") or sched.get("message") or "unschedulable")[:60]
                    if u > dl or not why:
                        dl, why = max(u, dl), (why + ", " if why else "") + f"unschedulable ({reason})"
                if dl is not Severity.OK:
                    worst = max(worst, dl)
                    notes.append(f"disk {dname} {why}")
                    items.append(Item(f"disk/{name}/{dname}", f"{name} {dname}", dl, why[:120],
                                      labels={"kind": "disk", "node": name, "disk": str(dname)}))
            pct = 100.0 * (total - avail) / total if total else 0.0
            node_rows.append({"name": name, "ready": is_ready, "disks": len(disks), "total": total,
                              "used": total - avail, "pct": round(pct, 1), "level": worst.name.lower(),
                              "schedulable": bool(spec.get("allowScheduling", True))})
        node_rows.sort(key=lambda r: ({"crit": 0, "warn": 1}.get(r["level"], 2), -r["pct"], r["name"]))
        facts.update(nodes=node_rows[:MAX_LISTED], node_count=len(node_rows),
                     nodes_down=sum(1 for r in node_rows if not r["ready"]),
                     disk_pct_max=max((r["pct"] for r in node_rows), default=0.0))

        facts["backups_read"] = backups is not None and bvols is not None
        if backups is not None and bvols is not None:
            self._backups(items, facts, known, backups, bvols, sev, now)
        write_since(ctx, self._since, self._since_saved)
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _backups(items: list[Item], facts: dict[str, Any], known: Mapping[str, str], backups: list[dict[str, Any]],
                 bvols: list[dict[str, Any]], sev: Mapping[str, str], now: float) -> None:
        """One backup job item per volume that has a backup volume; a failed newest backup is a warning."""
        last_ok: dict[str, float] = {}
        newest: dict[str, tuple[float, str, str]] = {}  # volume -> (time, state, error)
        for bv in bvols:
            md = bv.get("metadata") or {}
            # Longhorn 1.8+ names backup volumes per backup target and carries the volume in spec.volumeName
            vn = str((bv.get("spec") or {}).get("volumeName") or md.get("name") or "")
            at = parse_ts((bv.get("status") or {}).get("lastBackupAt"))
            if vn and at and at > last_ok.get(vn, 0.0):
                last_ok[vn] = at
        for b in backups:
            md, st = b.get("metadata") or {}, b.get("status") or {}
            vn = str(st.get("volumeName") or (md.get("labels") or {}).get("backup-volume") or "")
            state = str(st.get("state") or "")
            t = parse_ts(st.get("snapshotCreatedAt")) or parse_ts(md.get("creationTimestamp")) or 0.0
            if not vn:
                continue
            if state == "Completed":
                done = parse_ts(st.get("backupCreatedAt")) or t
                if done > last_ok.get(vn, 0.0):
                    last_ok[vn] = done
            if state in ("Completed", "Error") and (vn not in newest or t > newest[vn][0]):
                newest[vn] = (t, state, str(st.get("error") or ""))
        failed = never = 0
        for vn in sorted(known):
            if vn not in last_ok and vn not in newest:
                continue  # never backed up through Longhorn: not a backup job (recurring jobs may not be set)
            title = known[vn]
            ok = last_ok.get(vn)
            detail = (f"newest backup at {time.strftime('%Y-%m-%d %H:%M', time.gmtime(ok))} UTC" if ok
                      else "no good backup yet")
            items.append(Item(f"backup/{vn}", title, Severity.OK, detail, labels={
                "kind": "backup", "backup": title, "backup_last_ok": f"{ok:.0f}" if ok else ""}))
            n = newest.get(vn)
            if n and n[1] == "Error":
                failed += 1
                err = " ".join(n[2].split())[:80]
                items.append(Item(f"backup-failed/{vn}", title, Severity.parse(sev["backup_failed"]),
                                  f"newest backup failed {fmt_age(max(0.0, now - n[0]))} ago" + (f": {err}" if err else ""),
                                  labels={"kind": "backup_failed", "volume": vn}))
            if not ok:
                never += 1
        facts["backup_count"] = sum(1 for i in items if i.key.startswith("backup/"))
        facts["backups_failed"] = failed
        facts["backups_never"] = never
        olds = [v for k, v in last_ok.items() if k in known]
        facts["oldest_backup"] = min(olds, default=None)


# ---- widgets ------------------------------------------------------------------------------------------------


class SummaryWidget:
    """KPI blocks: volumes, rebuilds, nodes and the fullest disk, backups."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "volume_count" not in f:
            notice(canvas, view, "no data")
            return
        bad, deg = f.get("volumes_faulted", 0), f.get("volumes_degraded", 0)
        down = f.get("nodes_down", 0)
        tiles = [Tile("volumes", fmt_num(f["volume_count"]), C_RED if bad else C_YELLOW if deg else C_GREEN,
                      f"{bad} faulted" if bad else f"{deg} degraded" if deg else f"{f.get('volumes_healthy', 0)} healthy"),
                 Tile("rebuilding", fmt_num(f.get("volumes_rebuilding", 0)), C_YELLOW if f.get("volumes_rebuilding") else C_GREEN,
                      ""),
                 Tile("disks", f"{f.get('disk_pct_max', 0):.0f}%", C_RED if down else C_WHITE,
                      f"{down} node down" if down else f"{f.get('node_count', 0)} nodes")]
        if f.get("backups_read"):
            fl = f.get("backups_failed", 0)
            old = f.get("oldest_backup")
            tiles.append(Tile("backups", fmt_num(f.get("backup_count", 0)), C_YELLOW if fl else C_GREEN,
                              f"{fl} failed" if fl else f"oldest {fmt_age(max(0.0, view.now - old))}"
                              if isinstance(old, (int, float)) else ""))
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


VOL_COLUMNS = (Column("VOLUME", 10, 10), Column("STATE", 8, 5), Column("HEALTH", 8, 9), Column("SIZE", 5, 4, "r"),
               Column("REPL", 2, 2, "r"), Column("NODE", 5, 1))
_FG = {"crit": C_RED, "warn": C_YELLOW, "info": C_YELLOW}


class VolumesWidget:
    """A table of volumes, the worst first; the health column carries the rebuild progress."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        vols = view.facts.get("volumes")
        if not isinstance(vols, list):
            notice(canvas, view, "no data")
            return
        if not vols:
            notice(canvas, view, "no volumes")
            return
        rows = []
        for v in vols:
            fg = _FG.get(v.get("level"), C_WHITE)
            health = v.get("robustness") or "unknown"
            if v.get("rebuild") is not None:
                health = f"{health} {v['rebuild']:.0f}%"
            rows.append([v["name"], v.get("state") or "", Cell(health, fg),
                         fmt_bytes(v["size"]).replace("iB", "").replace(" ", "") if v.get("size") else "",
                         str(v["replicas"]) if v.get("replicas") is not None else "", v.get("node") or ""])
        draw_table(canvas, VOL_COLUMNS, rows)


class NodesWidget:
    """One bar per node: how full its Longhorn disks are."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        nodes = view.facts.get("nodes")
        if not isinstance(nodes, list):
            notice(canvas, view, "no data")
            return
        if not nodes:
            notice(canvas, view, "no nodes")
            return
        name_w = min(20, max(len(n["name"]) for n in nodes))
        texts = ["down" if not n["ready"] else f"{n['pct']:3.0f}% of {fmt_bytes(n['total'])}" for n in nodes]
        val_w = max(len(t) for t in texts)
        for y, (n, text) in enumerate(zip(nodes[: canvas.h], texts)):
            fg = C_RED if not n["ready"] else _FG.get(n["level"], C_GREEN)
            meter_row(canvas, y, n["name"], n["pct"] / 100, text, fg, name_w, val_w)


LonghornPlugin.widgets = {"summary": SummaryWidget, "volumes": VolumesWidget, "nodes": NodesWidget,
                          "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
VolumesWidget.size_hints = SizeHints((40, 3), (80, 12), None, "both")
NodesWidget.size_hints = SizeHints((30, 3), (60, 8), None, "both")
