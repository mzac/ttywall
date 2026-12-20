"""argocd plugin: Argo CD applications from the Kubernetes API (docs/plugins/argocd.md).

Read-only: only ``GET`` requests, to the list URL of the ``applications.argoproj.io`` custom resource (in one
namespace, or in all). It never touches Secrets, never syncs, refreshes or changes an application and needs no Argo
CD token. The connection is the one of the ``kubernetes`` plugin (the ServiceAccount in a cluster, or a kubeconfig,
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

API = "/apis/argoproj.io/v1alpha1"
NAMESPACE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_BODY = 32 * 1024 * 1024
PAGE = 500
MAX_PAGES = 20
MAX_LISTED = 300
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"degraded": "crit", "missing": "crit", "sync_failed": "warn", "out_of_sync": "info",
                     "progressing": "warn", "unknown": "info"}
GRACEFUL = ("out_of_sync", "progressing")  # normal for a while after a push: info until `grace` has passed


def _txt(v: Any, n: int = 120) -> str:
    return " ".join(str(v or "").split())[:n]


class ArgocdPlugin(Plugin):
    api = 1
    name = "argocd"
    title = "Argo CD"
    category = "containers"
    summary = "Argo CD applications (health, sync, failed syncs) from the Kubernetes API, no Argo CD token needed."
    keywords = ("argocd", "argo", "gitops", "kubernetes", "applications", "sync", "health")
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
            "namespace": {"type": "string", "default": "argocd", "pattern": "^$|" + NAMESPACE.pattern,
                          "title": "Argo CD namespace",
                          "description": "Where the Application objects live; empty: all namespaces",
                          "x-ttywall": {"order": 4, "group": "Scope"}},
            "ignore_apps": {"type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 100,
                            "title": "Ignore applications",
                            "description": "Patterns (* and ?) of the name, namespace/name or project/name: not "
                                           "published, so never a problem",
                            "x-ttywall": {"order": 5, "group": "Scope"}},
            "grace": {"type": "integer", "minimum": 0, "default": 600, "title": "Grace",
                      "description": "Seconds an application may be out of sync or progressing before it is a "
                                     "problem; until then it is info",
                      "x-ttywall": {"order": 6, "group": "Problems", "unit": "s"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "out_of_sync and progressing apply after the grace time; out_of_sync is "
                                        "info by default (manual sync): set warn where every app syncs itself",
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
        """All Application objects (GET of the list URL only, in pages)."""
        ns = str(ctx.config.get("namespace", "argocd") or "")
        if ns and not NAMESPACE.match(ns):
            raise ValueError("invalid namespace")
        url = f"{ep.base}{API}/namespaces/{ns}/applications" if ns else f"{ep.base}{API}/applications"
        session = ctx.http(**ep.http_options())
        out: list[dict[str, Any]] = []
        token = ""
        for _ in range(MAX_PAGES):
            params = {"limit": str(PAGE), **({"continue": token} if token else {})}
            async with session.get(url, params=params, headers={**ep.headers(), "Accept": "application/json"},
                                   allow_redirects=False) as r:
                if r.status in (401, 403):
                    raise AuthError(f"applications: HTTP {r.status} (check the ClusterRole for argoproj.io)")
                if r.status == 404:
                    raise ValueError("applications: not found: is Argo CD (argoproj.io/v1alpha1) installed?")
                if r.status != 200:
                    raise ConnectionError(f"API server answered HTTP {r.status} for applications")
                raw = await read_capped(r, MAX_BODY, "the applications list")
            try:
                body = json.loads(raw)
            except ValueError:
                raise ValueError("the API server answered non-JSON for applications") from None
            items = body.get("items") if isinstance(body, dict) else None
            if not isinstance(items, list):
                raise ValueError("unexpected applications answer from the API server")
            out += [o for o in items if isinstance(o, dict)]
            token = str(((body.get("metadata") or {}).get("continue")) or "")
            if not token:
                break
        return out

    async def test(self, ctx: Context) -> str:
        try:
            apps = await self._list(ctx, self._endpoint(ctx))
            return f"connected; {len(apps)} applications"
        finally:
            self._cleanup()

    async def poll(self, ctx: Context) -> Snapshot:
        try:
            apps = await self._list(ctx, self._endpoint(ctx))
        finally:
            self._cleanup()
        return self.evaluate(ctx, apps)

    # ---- evaluation ----------------------------------------------------------------------------------------

    def evaluate(self, ctx: Context, apps: list[dict[str, Any]]) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        grace = float(cfg.get("grace", 600))
        now = self._now()
        if not self._loaded:
            self._since, self._since_saved, self._loaded = read_since(ctx), {}, True
        ignore = [str(p) for p in cfg.get("ignore_apps") or []]
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for a in apps:
            md, spec, st = a.get("metadata") or {}, a.get("spec") or {}, a.get("status") or {}
            name, ns = str(md.get("name") or ""), str(md.get("namespace") or "")
            if not name:
                continue
            project = str(spec.get("project") or "default")
            if any(fnmatch.fnmatchcase(x, p) for p in ignore for x in (name, f"{ns}/{name}", f"{project}/{name}")):
                continue
            health = str((st.get("health") or {}).get("status") or "Unknown")
            sync = str((st.get("sync") or {}).get("status") or "Unknown")
            op = st.get("operationState") if isinstance(st.get("operationState"), dict) else {}
            phase = str(op.get("phase") or "")
            key = f"app/{ns}/{name}" if ns else f"app/{name}"
            seen.add(key)
            conds: list[tuple[str, str]] = []  # (severity key, why)
            if health == "Degraded":
                conds.append(("degraded", "degraded" + (f": {_txt((st.get('health') or {}).get('message'), 80)}"
                                                       if (st.get("health") or {}).get("message") else "")))
            elif health == "Missing":
                conds.append(("missing", "resources missing"))
            elif health == "Progressing":
                conds.append(("progressing", "progressing"))
            elif health == "Unknown":
                conds.append(("unknown", "health unknown"))
            if sync == "OutOfSync":
                conds.append(("out_of_sync", "out of sync"))
            elif sync == "Unknown" and health != "Unknown":
                conds.append(("unknown", "sync status unknown"))
            if phase in ("Failed", "Error") and sync != "Synced":  # after a later good sync the old result is stale
                m = _txt(op.get("message"), 80)
                conds.append(("sync_failed", f"last sync {phase.lower()}" + (f": {m}" if m else "")))
            level, why, graceful_only = Severity.OK, [], True
            for k, text in conds:
                s = Severity.parse(sev[k])
                why.append(text)
                if k not in GRACEFUL:
                    graceful_only = False
                    level = max(level, s)
            since = None
            gkey = "grace/" + key  # its own clock: a degraded app that starts to sync later still gets the grace
            if conds:
                prev = self._since.get(key)
                since = prev[1] if prev else now
                self._since[key] = (Severity.WARN, since)
                graces = [Severity.parse(sev[k]) for k, _ in conds if k in GRACEFUL]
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
            title = f"{ns}/{name}" if ns and not cfg.get("namespace", "argocd") else name
            detail = ", ".join(why) if why else f"{health.lower()}, {sync.lower()}"
            items.append(Item(key, title, level, detail, since if level is not Severity.OK else None,
                              labels={"kind": "application", "project": project, "health": health, "sync": sync}))
            rows.append({"name": title, "project": project, "health": health, "sync": sync, "phase": phase,
                         "level": level.name.lower(), "automated": bool((spec.get("syncPolicy") or {}).get("automated"))})
        for k in [k for k in self._since if k.removeprefix("grace/") not in seen]:
            del self._since[k]
        rows.sort(key=lambda r: ({"crit": 0, "warn": 1, "info": 2}.get(r["level"], 3), r["name"]))
        facts = {"apps": rows[:MAX_LISTED], "app_count": len(rows),
                 "apps_healthy": sum(1 for r in rows if r["health"] == "Healthy"),
                 "apps_degraded": sum(1 for r in rows if r["health"] in ("Degraded", "Missing")),
                 "apps_progressing": sum(1 for r in rows if r["health"] == "Progressing"),
                 "apps_out_of_sync": sum(1 for r in rows if r["sync"] == "OutOfSync"),
                 "apps_sync_failed": sum(1 for r in rows if r["phase"] in ("Failed", "Error") and r["sync"] != "Synced")}
        write_since(ctx, self._since, self._since_saved)
        return Snapshot(items=tuple(items), facts=facts)


# ---- widgets ------------------------------------------------------------------------------------------------

_FG = {"crit": C_RED, "warn": C_YELLOW, "info": C_YELLOW}


class SummaryWidget:
    """KPI blocks: applications, unhealthy, out of sync, failed syncs."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "app_count" not in f:
            notice(canvas, view, "no data")
            return
        bad, oos, fail = f.get("apps_degraded", 0), f.get("apps_out_of_sync", 0), f.get("apps_sync_failed", 0)
        tiles = [Tile("apps", fmt_num(f["app_count"]), C_RED if bad else C_GREEN,
                      f"{bad} unhealthy" if bad else f"{f.get('apps_healthy', 0)} healthy"),
                 Tile("progressing", fmt_num(f.get("apps_progressing", 0)),
                      C_YELLOW if f.get("apps_progressing") else C_GREEN, ""),
                 Tile("out of sync", fmt_num(oos), C_YELLOW if oos else C_GREEN, ""),
                 Tile("sync failed", fmt_num(fail), C_YELLOW if fail else C_GREEN, "")]
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


APP_COLUMNS = (Column("APPLICATION", 10, 10), Column("HEALTH", 8, 5), Column("SYNC", 6, 4), Column("PROJECT", 5, 1))


class AppsWidget:
    """A table of applications, the worst first."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        apps = view.facts.get("apps")
        if not isinstance(apps, list):
            notice(canvas, view, "no data")
            return
        if not apps:
            notice(canvas, view, "no applications")
            return
        rows = []
        for a in apps:
            fg = _FG.get(a.get("level"), C_WHITE)
            sync = "failed" if a.get("phase") in ("Failed", "Error") and a["sync"] != "Synced" else a["sync"]
            rows.append([a["name"], Cell(a["health"], fg), Cell(sync, fg if a["sync"] != "Synced" else C_WHITE),
                         a.get("project") or ""])
        draw_table(canvas, APP_COLUMNS, rows)


ArgocdPlugin.widgets = {"summary": SummaryWidget, "apps": AppsWidget, "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
AppsWidget.size_hints = SizeHints((40, 3), (80, 12), None, "both")
