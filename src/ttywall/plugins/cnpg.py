"""cnpg plugin: CloudNativePG clusters from the Kubernetes API (docs/plugins/cnpg.md).

Read-only: only ``GET`` requests, to the list URL of the ``clusters.postgresql.cnpg.io`` custom resource (in one
namespace, or in all). It never touches Secrets, never changes a cluster, backup or switchover and needs no database
login. It polls (the list is one small request) instead of keeping a watch open. The connection is the one of the ``kubernetes`` plugin (the ServiceAccount in a cluster, or a kubeconfig,
or an API server URL with a token).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
import ttywall.plugins.kubernetes as K
from ttywall.plugins._common import (C_GREEN, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile, draw_table,
                                     draw_tiles, fmt_age, fmt_num, notice, read_capped, read_since, write_since)

API = "/apis/postgresql.cnpg.io/v1"
NAMESPACE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_BODY = 32 * 1024 * 1024
PAGE = 500
MAX_PAGES = 20
MAX_LISTED = 300
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"unrecoverable": "crit", "down": "crit", "no_primary": "crit", "degraded": "warn",
                     "phase": "warn", "archiving": "warn"}
# normal for a while during a failover, a rolling update or a scale-up: info until `grace` has passed
GRACEFUL = ("no_primary", "degraded", "phase")
HEALTHY_PHASE = "cluster in healthy state"


def _txt(v: Any, n: int = 120) -> str:
    return " ".join(str(v or "").split())[:n]


class CnpgPlugin(Plugin):
    api = 1
    name = "cnpg"
    title = "CloudNativePG"
    category = "containers"
    summary = "CloudNativePG clusters (phase, ready instances, primary, archiving) from the Kubernetes API."
    keywords = ("cnpg", "cloudnativepg", "postgres", "postgresql", "database", "kubernetes", "cluster")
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
            "namespace": {"type": "string", "default": "", "pattern": "^$|" + NAMESPACE.pattern,
                          "title": "Namespace",
                          "description": "Where the Cluster objects live; empty: all namespaces",
                          "x-ttywall": {"order": 4, "group": "Scope"}},
            "ignore_clusters": {"type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 100,
                            "title": "Ignore clusters",
                            "description": "Patterns (* and ?) of the name or namespace/name: not published, so "
                                           "never a problem",
                            "x-ttywall": {"order": 5, "group": "Scope"}},
            "grace": {"type": "integer", "minimum": 0, "default": 600, "title": "Grace",
                      "description": "Seconds a cluster may be in a transitional phase, miss an instance or have no "
                                     "primary (failover, rolling update) before it is a problem; until then info",
                      "x-ttywall": {"order": 6, "group": "Problems", "unit": "s"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "no_primary, degraded and phase apply after the grace time",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d} for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 7, "group": "Problems", "advanced": True}},
        },
    }

    @staticmethod
    def contexts(text: str) -> tuple[list[str], str | None]:
        return K.kubeconfig_contexts(text)

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        K.KubernetesPlugin.check_secret(name, text, config)

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._since: dict[str, tuple[Severity, float]] = {}
        self._since_saved: dict[str, Any] = {}
        self._loaded = False
        self._tmp: list[str] = []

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

    async def _list(self, ctx: Context, ep: K.Endpoint) -> list[dict[str, Any]]:
        """All Cluster objects (GET of the list URL only, in pages)."""
        ns = str(ctx.config.get("namespace", "") or "")
        if ns and not NAMESPACE.match(ns):
            raise ValueError("invalid namespace")
        url = f"{ep.base}{API}/namespaces/{ns}/clusters" if ns else f"{ep.base}{API}/clusters"
        session = ctx.http(**ep.http_options())
        out: list[dict[str, Any]] = []
        token = ""
        for _ in range(MAX_PAGES):
            params = {"limit": str(PAGE), **({"continue": token} if token else {})}
            async with session.get(url, params=params, headers={**ep.headers(), "Accept": "application/json"},
                                   allow_redirects=False) as r:
                if r.status in (401, 403):
                    raise AuthError(f"clusters: HTTP {r.status} (check the ClusterRole for postgresql.cnpg.io)")
                if r.status == 404:
                    raise ValueError("clusters: not found: is CloudNativePG (postgresql.cnpg.io/v1) installed?")
                if r.status != 200:
                    raise ConnectionError(f"API server answered HTTP {r.status} for clusters")
                raw = await read_capped(r, MAX_BODY, "the clusters list")
            try:
                body = json.loads(raw)
            except ValueError:
                raise ValueError("the API server answered non-JSON for clusters") from None
            items = body.get("items") if isinstance(body, dict) else None
            if not isinstance(items, list):
                raise ValueError("unexpected clusters answer from the API server")
            out += [o for o in items if isinstance(o, dict)]
            token = str(((body.get("metadata") or {}).get("continue")) or "")
            if not token:
                break
        return out

    async def test(self, ctx: Context) -> str:
        try:
            found = await self._list(ctx, self._endpoint(ctx))
            return f"connected; {len(found)} clusters"
        finally:
            self._cleanup()

    async def poll(self, ctx: Context) -> Snapshot:
        try:
            found = await self._list(ctx, self._endpoint(ctx))
        finally:
            self._cleanup()
        return self.evaluate(ctx, found)

    # ---- evaluation ----------------------------------------------------------------------------------------

    def evaluate(self, ctx: Context, found: list[dict[str, Any]]) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        grace = float(cfg.get("grace", 600))
        now = self._now()
        if not self._loaded:
            self._since, self._since_saved, self._loaded = read_since(ctx), {}, True
        ignore = [str(p) for p in cfg.get("ignore_clusters") or []]
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for c in found:
            md, spec, st = c.get("metadata") or {}, c.get("spec") or {}, c.get("status") or {}
            name, ns = str(md.get("name") or ""), str(md.get("namespace") or "")
            if not name:
                continue
            if any(fnmatch.fnmatchcase(x, p) for p in ignore for x in (name, f"{ns}/{name}")):
                continue
            ann = md.get("annotations") if isinstance(md.get("annotations"), dict) else {}
            hibernated = str(ann.get("cnpg.io/hibernation") or "").lower() == "on"
            desired = _int(spec.get("instances"), 1)
            ready = _int(st.get("readyInstances"), 0)
            phase = _txt(st.get("phase"), 80)
            primary = _txt(st.get("currentPrimary"), 63)
            conds = {str(x.get("type")): x for x in (st.get("conditions") or []) if isinstance(x, dict)}
            key = f"cluster/{ns}/{name}" if ns else f"cluster/{name}"
            seen.add(key)
            found_c: list[tuple[str, str]] = []  # (severity key, why)
            if not hibernated:
                low = phase.lower()
                if "unrecoverable" in low:
                    found_c.append(("unrecoverable", f"unrecoverable: {phase}"))
                if desired > 0 and ready == 0 and phase:
                    found_c.append(("down", f"no instance ready (0/{desired})"))
                elif ready < desired:
                    found_c.append(("degraded", f"{ready}/{desired} instances ready"))
                if not primary and phase:
                    found_c.append(("no_primary", "no primary"))
                if phase and low != HEALTHY_PHASE and "unrecoverable" not in low:
                    found_c.append(("phase", phase))
                arch = conds.get("ContinuousArchiving")
                if arch and str(arch.get("status")) == "False":
                    found_c.append(("archiving", "WAL archiving failing"))
                if not phase:
                    found_c.append(("phase", "no status yet"))
            level, why, graceful_only = Severity.OK, [], True
            for k, text in found_c:
                why.append(text)
                if k not in GRACEFUL:
                    graceful_only = False
                    level = max(level, Severity.parse(sev[k]))
            since = None
            gkey = "grace/" + key  # its own clock: a failover that follows a crit state still gets the grace
            if found_c:
                prev = self._since.get(key)
                since = prev[1] if prev else now
                self._since[key] = (Severity.WARN, since)
                graces = [Severity.parse(sev[k]) for k, _ in found_c if k in GRACEFUL]
                if graces:
                    gprev = self._since.get(gkey)
                    gsince = gprev[1] if gprev else now
                    self._since[gkey] = (Severity.INFO, gsince)
                    late = now - gsince >= grace
                    level = max(level, max(graces) if late else min(max(graces), Severity.INFO))
                    if not late and graceful_only:
                        why.append(f"for {fmt_age(max(0.0, now - gsince))}")
                else:
                    self._since.pop(gkey, None)
            else:
                self._since.pop(key, None)
                self._since.pop(gkey, None)
            title = f"{ns}/{name}" if ns and not cfg.get("namespace", "") else name
            detail = ", ".join(why) if why else ("hibernated" if hibernated else f"{ready}/{desired} ready, primary {primary}")
            items.append(Item(key, title, level, detail, since if level is not Severity.OK else None,
                              labels={"kind": "cluster", "namespace": ns, "phase": phase}))
            rows.append({"name": title, "phase": phase, "ready": ready, "desired": desired, "primary": primary,
                         "hibernated": hibernated, "level": level.name.lower(), "why": _txt(", ".join(why), 120)})
        for k in [k for k in self._since if k.removeprefix("grace/") not in seen]:
            del self._since[k]
        rows.sort(key=lambda r: ({"crit": 0, "warn": 1, "info": 2}.get(r["level"], 3), r["name"]))
        facts = {"clusters": rows[:MAX_LISTED], "cluster_count": len(rows),
                 "clusters_healthy": sum(1 for r in rows if r["level"] == "ok"),
                 "clusters_degraded": sum(1 for r in rows if r["level"] in ("warn", "crit")),
                 "instances_ready": sum(r["ready"] for r in rows), "instances": sum(r["desired"] for r in rows),
                 "clusters_no_primary": sum(1 for r in rows if not r["primary"] and not r["hibernated"])}
        write_since(ctx, self._since, self._since_saved)
        return Snapshot(items=tuple(items), facts=facts)


def _int(v: Any, default: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else default


# ---- widgets ------------------------------------------------------------------------------------------------

_FG = {"crit": C_RED, "warn": C_YELLOW, "info": C_YELLOW}


class SummaryWidget:
    """KPI blocks: clusters, instances ready, clusters without a primary."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "cluster_count" not in f:
            notice(canvas, view, "no data")
            return
        bad, np = f.get("clusters_degraded", 0), f.get("clusters_no_primary", 0)
        inst, rdy = f.get("instances", 0), f.get("instances_ready", 0)
        tiles = [Tile("clusters", fmt_num(f["cluster_count"]), C_RED if bad else C_GREEN,
                      f"{bad} unhealthy" if bad else f"{f.get('clusters_healthy', 0)} healthy"),
                 Tile("instances", f"{rdy}/{inst}", C_YELLOW if rdy < inst else C_GREEN, "ready"),
                 Tile("no primary", fmt_num(np), C_RED if np else C_GREEN, "")]
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


CLUSTER_COLUMNS = (Column("CLUSTER", 10, 10), Column("READY", 5, 5), Column("PRIMARY", 8, 3), Column("PHASE", 8, 1))


class ClustersWidget:
    """A table of clusters, the worst first."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = view.facts.get("clusters")
        if not isinstance(rows_in, list):
            notice(canvas, view, "no data")
            return
        if not rows_in:
            notice(canvas, view, "no clusters")
            return
        rows = []
        for c in rows_in:
            fg = _FG.get(c.get("level"), C_WHITE)
            rows.append([c["name"], Cell(f"{c['ready']}/{c['desired']}", fg if c["ready"] < c["desired"] else C_WHITE),
                         Cell(c.get("primary") or "none", fg if not c.get("primary") else C_WHITE),
                         Cell(_state_text(c), fg)])
        draw_table(canvas, CLUSTER_COLUMNS, rows)


def _state_text(c: Mapping[str, Any]) -> str:
    """The PHASE column: the phase, or the reason when the phase is healthy but something else is wrong."""
    if c.get("hibernated"):
        return "hibernated"
    phase = str(c.get("phase") or "")
    if c.get("level") != "ok" and c.get("why") and phase.lower() == HEALTHY_PHASE:
        return str(c["why"])
    return phase


CnpgPlugin.widgets = {"summary": SummaryWidget, "clusters": ClustersWidget, "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
ClustersWidget.size_hints = SizeHints((40, 3), (80, 12), None, "both")
