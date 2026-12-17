"""kubernetes plugin: list + watch with aiohttp (docs/architecture.md 1.1).

One informer per resource kind keeps a slimmed cache of the objects (list, then watch with bookmarks,
re-list on ``410 Gone`` and every ``resync`` seconds). The plugin only ever sends GET requests, never
touches Secrets, and recomputes its problems from the caches (at most four times a second).

A node or workload carrying the maintenance annotation (``ttywall/maintenance`` by default, key
configurable) is never a problem: its problems are shown as ``info`` ("maintenance").
"""

from __future__ import annotations

from ttywall.plugin_api import SizeHints

import asyncio
import functools
import json
import os
import re
import tempfile
import time
from base64 import b64decode
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot,
                                SourceView, TermProfile)
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell,
                                     ProblemsWidget, bar, draw_table, fmt_age, notice)

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"  # module level so tests can point it elsewhere
MIN_PUBLISH = 0.25
EVENT_WINDOW = 900.0
MAX_EVENTS = 30
WAITING_IMAGE = {"ImagePullBackOff", "ErrImagePull", "InvalidImageName", "ErrImageNeverPull"}
WAITING_CONFIG = {"CreateContainerConfigError", "CreateContainerError", "RunContainerError"}
PRESSURE = ("MemoryPressure", "DiskPressure", "PIDPressure", "NetworkUnavailable")
SEVERITY_DEFAULTS = {
    "node_notready": "crit", "node_pressure": "warn", "cordoned": "warn", "crashloop": "crit",
    "imagepull": "warn", "pod_error": "warn", "pending": "warn", "oomkilled": "warn", "workload": "warn",
    "workload_down": "crit", "job_failed": "warn", "cronjob": "warn", "pvc_lost": "crit", "pdb": "warn",
    "event": "info",
}

# kind -> (path, namespaced)
KINDS: dict[str, tuple[str, bool]] = {  # in priority order: the first WATCH_BUDGET informers are watched
    "nodes": ("/api/v1/nodes", False),
    "pods": ("/api/v1/pods", True),
    "deployments": ("/apis/apps/v1/deployments", True),
    "statefulsets": ("/apis/apps/v1/statefulsets", True),
    "daemonsets": ("/apis/apps/v1/daemonsets", True),
    "jobs": ("/apis/batch/v1/jobs", True),
    "cronjobs": ("/apis/batch/v1/cronjobs", True),
    "pvcs": ("/api/v1/persistentvolumeclaims", True),
    "pdbs": ("/apis/policy/v1/poddisruptionbudgets", True),
    "events": ("/api/v1/events", True),
}
WATCH_BUDGET = 3
"""``ctx.http()`` allows 4 concurrent connections per source and a watch holds one for as long as it
runs: three watches (nodes, pods, deployments) leave one connection for the lists of everything else,
which is polled every ``poll_interval`` seconds."""

# ---- slimming (only these fields of an object are kept) ---------------------------------------

_META = {"name": 1, "namespace": 1, "creationTimestamp": 1, "deletionTimestamp": 1,
         "ownerReferences": [{"kind": 1, "name": 1}]}
_COND = [{"type": 1, "status": 1, "reason": 1, "message": 1, "lastTransitionTime": 1}]
_CSTAT = [{"name": 1, "restartCount": 1, "ready": 1, "state": {"waiting": {"reason": 1, "message": 1},
           "terminated": {"reason": 1, "finishedAt": 1}},
           "lastState": {"terminated": {"reason": 1, "finishedAt": 1}}}]
_SLIM: dict[str, dict[str, Any]] = {
    "nodes": {"metadata": _META, "spec": {"unschedulable": 1},
              "status": {"conditions": _COND, "nodeInfo": {"kubeletVersion": 1}}},
    "pods": {"metadata": _META, "spec": {"nodeName": 1},
             "status": {"phase": 1, "reason": 1, "conditions": _COND, "containerStatuses": _CSTAT,
                        "initContainerStatuses": _CSTAT}},
    "events": {"metadata": _META, "type": 1, "reason": 1, "message": 1, "count": 1, "lastTimestamp": 1,
               "eventTime": 1, "involvedObject": {"kind": 1, "name": 1, "namespace": 1}},
    "pvcs": {"metadata": _META, "status": {"phase": 1}},
    "deployments": {"metadata": _META, "spec": {"replicas": 1},
                    "status": {"replicas": 1, "readyReplicas": 1, "availableReplicas": 1, "conditions": _COND}},
    "statefulsets": {"metadata": _META, "spec": {"replicas": 1}, "status": {"replicas": 1, "readyReplicas": 1}},
    "daemonsets": {"metadata": _META, "status": {"desiredNumberScheduled": 1, "numberReady": 1,
                                                 "numberUnavailable": 1}},
    "jobs": {"metadata": _META, "status": {"succeeded": 1, "failed": 1, "conditions": _COND}},
    "cronjobs": {"metadata": _META, "spec": {"schedule": 1, "suspend": 1},
                 "status": {"lastScheduleTime": 1, "lastSuccessfulTime": 1}},
    "pdbs": {"metadata": _META, "status": {"currentHealthy": 1, "desiredHealthy": 1, "expectedPods": 1}},
}


def _pick(obj: Any, tree: Any) -> Any:
    if isinstance(tree, list):
        return [_pick(o, tree[0]) for o in obj] if isinstance(obj, list) else []
    if isinstance(tree, dict):
        if not isinstance(obj, dict):
            return {}
        return {k: _pick(obj[k], t) for k, t in tree.items() if k in obj}
    return obj


def slim(kind: str, obj: Mapping[str, Any], annotation: str) -> dict[str, Any]:
    out = _pick(obj, _SLIM[kind])
    meta = obj.get("metadata") or {}
    ann = (meta.get("annotations") or {}).get(annotation)
    if ann is not None:
        out.setdefault("metadata", {})["annotations"] = {annotation: str(ann)}
    if kind == "nodes":
        roles = [k.split("/", 1)[1] for k in (meta.get("labels") or {}) if k.startswith("node-role.kubernetes.io/")]
        out.setdefault("metadata", {})["roles"] = sorted(r for r in roles if r)
    return out


# ---- time helpers --------------------------------------------------------------------------------


def ts(s: Any) -> float | None:
    if not s or not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


_ALIASES = {"@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *", "@weekly": "0 0 * * 0",
            "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@hourly": "0 * * * *"}


_NAMES = {n: i for i, n in enumerate(("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"))}
_MONTHS = {n: i + 1 for i, n in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                           "NOV", "DEC"))}


def _field(spec: str, lo: int, hi: int) -> set[int]:
    names = _MONTHS if (lo, hi) == (1, 12) else _NAMES if (lo, hi) == (0, 7) else {}
    for n, v in names.items():  # MON-FRI, JAN,JUL (cron accepts names in these two fields)
        spec = re.sub(rf"(?i)\b{n}\b", str(v), spec)
    out: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, _, st = part.partition("/")
            step = int(st)
        if part in ("*", "?"):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = int(part)
            b = hi if step != 1 else a
        out |= set(range(a, b + 1, step))
    return {v for v in out if lo <= v <= hi}


@functools.lru_cache(maxsize=512)
def cron_period(schedule: str) -> float | None:
    """The LONGEST gap in seconds between two consecutive runs of a 5-field cron schedule (None when it
    cannot be told or runs less than twice in four years). The longest gap, not the first: a weekday job
    ("0 3 * * 1-5") is 3 days apart over a weekend, and "no success within 2 periods" must not fire every
    Monday. Time zones do not matter for a gap. Day by day over four years (one of them a leap year);
    cached, because problems are re-evaluated up to four times a second on the event loop."""
    sched = re.sub(r"^\s*(CRON_)?TZ=\S+\s+", "", schedule)  # a time zone does not change the gaps
    sched = _ALIASES.get(sched.strip(), sched.strip())
    f = sched.split()
    if len(f) != 5:
        return None
    try:
        mins, hours, dom, mon, dow = (_field(f[0], 0, 59), _field(f[1], 0, 23), _field(f[2], 1, 31),
                                      _field(f[3], 1, 12), {d % 7 for d in _field(f[4], 0, 7)})
    except ValueError:
        return None
    times = sorted(h * 60 + m for h in hours for m in mins)  # minutes of the day
    if not times or not dom or not mon or not dow:
        return None
    dom_any, dow_any = f[2].startswith(("*", "?")), f[4].startswith(("*", "?"))

    def runs_on(d: datetime) -> bool:
        if d.month not in mon:
            return False
        if dom_any and dow_any:
            return True
        if dow_any:
            return d.day in dom
        if dom_any:
            return d.isoweekday() % 7 in dow
        return d.day in dom or d.isoweekday() % 7 in dow  # both restricted: cron runs on either

    gap = max((b - a for a, b in zip(times, times[1:])), default=0)  # within one day
    day0 = datetime(2001, 1, 1, tzinfo=timezone.utc)
    prev: int | None = None
    count = 0
    for i in range(4 * 365 + 2):  # 2001-01-01 .. 2005-01-01 (2004 is a leap year)
        if runs_on(day0 + timedelta(days=i)):
            count += len(times)
            if prev is not None:
                gap = max(gap, (i - prev) * 1440 + times[0] - times[-1])
            prev = i
    return gap * 60.0 if count >= 2 and gap > 0 else None


# ---- connection details --------------------------------------------------------------------------


@dataclass
class Endpoint:
    base: str
    token: Callable[[], str]
    ca_file: str | None = None
    client_cert: str | None = None
    client_key: str | None = None

    def http_options(self) -> dict[str, str]:
        out = {"ca_file": self.ca_file} if self.ca_file else {}
        if self.client_cert and self.client_key:
            out.update(client_cert=self.client_cert, client_key=self.client_key)
        return out

    def headers(self) -> dict[str, str]:
        t = self.token()
        return {"Authorization": f"Bearer {t}"} if t else {}


def _read(path: str) -> str:
    return Path(path).read_text().strip()


def _parse_yaml(text: str) -> dict[str, Any]:
    import yaml  # PyYAML is already a ttywall dependency; imported lazily (kubeconfig is YAML)

    try:
        cfg = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:  # its message quotes the offending line: never let file content reach a log
        mark = getattr(e, "problem_mark", None)
        raise ValueError(f"kubeconfig is not valid YAML (line {mark.line + 1 if mark else '?'})") from None
    if not isinstance(cfg, dict):
        raise ValueError("kubeconfig is not a kubeconfig (no mapping at the top)")
    return cfg


def kubeconfig_contexts(text: str) -> tuple[list[str], str | None]:
    """The context names of a kubeconfig and its ``current-context``. Nothing else leaves the file."""
    cfg = _parse_yaml(text)
    names = [str(e["name"]) for e in cfg.get("contexts") or [] if isinstance(e, dict) and e.get("name")]
    cur = cfg.get("current-context")
    return names, (str(cur) if cur else None)


def _private_file(tmpdir: list[str], name: str, data: bytes, prefix: str = "ttywall-k8s-") -> str:
    d = tempfile.mkdtemp(prefix=prefix)  # mode 0700
    tmpdir.append(d)
    path = os.path.join(d, name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path


def _b64(v: Any, what: str) -> bytes:
    try:
        return b64decode(str(v), validate=False)
    except Exception:  # noqa: BLE001
        raise ValueError(f"kubeconfig {what} is not valid base64") from None


def parse_kubeconfig(text: str, context: str | None, tmpdir: list[str], base_dir: Path | None) -> Endpoint:
    """An :class:`Endpoint` from kubeconfig text. ``base_dir`` is the directory relative file references are
    resolved against; ``None`` (a pasted kubeconfig) means file references are refused: embed the data."""
    cfg = _parse_yaml(text)

    def named(section: str, name: str) -> dict[str, Any]:
        for e in cfg.get(section) or []:
            if isinstance(e, dict) and e.get("name") == name:
                return e.get(section[:-1]) or {}
        raise ValueError(f"kubeconfig has no {section[:-1]} {name!r}")

    def file_ref(v: Any, what: str) -> str:
        if base_dir is None:
            raise ValueError(f"kubeconfig {what} points to a file: a pasted kubeconfig must embed it "
                             f"(use the -data form, e.g. kubectl config view --raw --flatten)")
        return str(base_dir / str(v))

    ctx_name = context or cfg.get("current-context")
    if not ctx_name:
        raise ValueError("kubeconfig has no current-context: choose a context")
    c = named("contexts", ctx_name)
    cluster, user = named("clusters", c.get("cluster", "")), named("users", c.get("user", ""))
    server = str(cluster.get("server") or "")
    if not server:
        raise ValueError("kubeconfig cluster has no server")
    if not re.match(r"^https?://[^/\s]+", server):
        raise ValueError("kubeconfig server must be an http(s) URL")
    ca: str | None = None
    if cluster.get("certificate-authority"):
        ca = file_ref(cluster["certificate-authority"], "certificate-authority")
    elif cluster.get("certificate-authority-data"):  # a CA certificate is public: a private temp file is enough
        ca = _private_file(tmpdir, "ca.crt", _b64(cluster["certificate-authority-data"], "certificate-authority-data"),
                           "ttywall-k8s-ca-")
    cert = key = None
    getter: Callable[[], str]
    if user.get("token"):
        tok = str(user["token"])
        getter = lambda: tok  # noqa: E731
    elif user.get("tokenFile"):
        tf = file_ref(user["tokenFile"], "tokenFile")
        getter = lambda: _read(tf)  # noqa: E731
    elif user.get("client-certificate-data") or user.get("client-certificate"):
        if user.get("client-certificate-data") and user.get("client-key-data"):
            cert = _private_file(tmpdir, "client.crt", _b64(user["client-certificate-data"], "client-certificate-data"))
            key = _private_file(tmpdir, "client.key", _b64(user["client-key-data"], "client-key-data"))
        elif user.get("client-certificate") and user.get("client-key"):
            cert, key = file_ref(user["client-certificate"], "client-certificate"), file_ref(user["client-key"], "client-key")
        else:
            raise ValueError("kubeconfig user has a client certificate but no client key")
        getter = lambda: ""  # noqa: E731
    else:
        raise ValueError("kubeconfig user needs a token, a tokenFile or a client certificate and key "
                         "(exec plugins and auth providers are not supported)")
    return Endpoint(server.rstrip("/"), getter, ca, cert, key)


def load_kubeconfig(path: str, context: str | None, tmpdir: list[str]) -> Endpoint:
    try:
        text = Path(path).read_text()
    except UnicodeDecodeError:
        raise ValueError("kubeconfig is not a text file") from None
    return parse_kubeconfig(text, context, tmpdir, Path(path).parent)


class _ApiError(Exception):
    def __init__(self, status: int, kind: str) -> None:
        super().__init__(f"API server answered HTTP {status} for {kind}")
        self.status = status


# ---- informers -------------------------------------------------------------------------------------


class _Informer:
    """List + watch of one resource (optionally one namespace) into ``cache``."""

    def __init__(self, plugin: "KubernetesPlugin", ctx: Context, ep: Endpoint, kind: str, ns: str | None,
                 watch: bool) -> None:
        self.p, self.ctx, self.ep, self.kind, self.ns, self.watch = plugin, ctx, ep, kind, ns, watch
        path, namespaced = KINDS[kind]
        if ns and namespaced:
            head, _, tail = path.rpartition("/")
            path = f"{head}/namespaces/{ns}/{tail}"
        self.path = path
        self.cache: dict[tuple[str, str], dict[str, Any]] = {}
        self.synced = asyncio.Event()
        self.connected = False
        self.down_since: float | None = None
        self.rv = ""
        self.missing = False  # the API server does not serve this kind (404)
        self.watch_timeout = int(ctx.config.get("watch_timeout", 300))

    def _params(self, **extra: Any) -> dict[str, str]:
        p = {k: str(v) for k, v in extra.items()}
        if self.kind == "events":
            p["fieldSelector"] = "type=Warning"
        return p

    def _headers(self) -> dict[str, str]:
        return {**self.ep.headers(), "Accept": "application/json"}

    def _put(self, obj: Mapping[str, Any]) -> None:
        m = obj.get("metadata") or {}
        self.cache[(m.get("namespace", ""), m.get("name", ""))] = slim(self.kind, obj, self.p.annotation)

    def _drop(self, obj: Mapping[str, Any]) -> None:
        m = obj.get("metadata") or {}
        self.cache.pop((m.get("namespace", ""), m.get("name", "")), None)

    async def _list(self, session: aiohttp.ClientSession) -> None:
        async with session.get(self.ep.base + self.path, headers=self._headers(), params=self._params(),
                               timeout=aiohttp.ClientTimeout(total=120, connect=10)) as r:
            if r.status != 200:
                raise _ApiError(r.status, self.kind)
            body = await r.json(content_type=None)
        self.cache.clear()
        for o in body.get("items") or []:
            self._put(o)
        self.rv = str((body.get("metadata") or {}).get("resourceVersion", ""))
        self.p.dirty.set()

    async def _watch(self, session: aiohttp.ClientSession, until: float) -> bool:
        """One watch request; returns False when a re-list is needed (410 Gone)."""
        params = self._params(watch=1, allowWatchBookmarks="true", resourceVersion=self.rv,
                              timeoutSeconds=max(1, min(self.watch_timeout, int(until - time.monotonic()))))
        async with session.get(self.ep.base + self.path, headers=self._headers(), params=params,
                               timeout=aiohttp.ClientTimeout(total=None, connect=10,
                                                             sock_read=self.watch_timeout + 30)) as r:
            if r.status == 410:
                return False
            if r.status != 200:
                raise _ApiError(r.status, self.kind)
            self._up()
            buf = b""
            async for chunk in r.content.iter_any():
                buf += chunk
                while b"\n" in buf:
                    line, _, buf = buf.partition(b"\n")
                    if line.strip() and not self._event(json.loads(line)):
                        return False
        return True

    def _event(self, ev: Mapping[str, Any]) -> bool:
        t, obj = ev.get("type"), ev.get("object") or {}
        if t == "ERROR":
            return False if (obj.get("code") == 410 or obj.get("reason") in ("Expired", "Gone")) else self._fail_event(obj)
        rv = (obj.get("metadata") or {}).get("resourceVersion")
        if rv:
            self.rv = str(rv)
        if t in ("ADDED", "MODIFIED"):
            self._put(obj)
            self.p.dirty.set()
        elif t == "DELETED":
            self._drop(obj)
            self.p.dirty.set()
        return True

    def _fail_event(self, obj: Mapping[str, Any]) -> bool:
        raise _ApiError(int(obj.get("code") or 500), self.kind)

    def _up(self) -> None:
        self.connected, self.down_since = True, None

    def _down(self) -> None:
        self.connected = False
        if self.down_since is None:
            self.down_since = time.monotonic()

    async def run(self) -> None:
        session = self.ctx.http(**self.ep.http_options())
        backoff = 0.25
        resync = float(self.ctx.config.get("resync", 300))
        poll = float(self.ctx.config.get("poll_interval", 15))
        while True:  # list, then watch until a re-list is due (410 Gone, resync)
            try:
                await self._list(session)
            except asyncio.CancelledError:
                raise
            except _ApiError as e:
                if e.status != 404:
                    self._failed(e)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue
                # the API group is not served by this cluster (an old policy/v1, a trimmed distribution):
                # nothing of that kind to show, and no reason to fail the whole source over it
                if not self.missing:
                    self.ctx.logger.warning("%s: not served by this API server (HTTP 404); ignored", self.kind)
                self.missing = True
                self.cache.clear()
                self._up()
                self.synced.set()
                await asyncio.sleep(resync)
                continue
            except Exception as e:  # noqa: BLE001
                self._failed(e)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            self._up()
            self.synced.set()
            self.missing = False
            backoff = 0.25
            if not self.watch:
                await asyncio.sleep(poll)
                continue
            until = time.monotonic() + resync
            while time.monotonic() < until:
                try:
                    if not await self._watch(session, until):
                        break  # 410: re-list
                    backoff = 0.25
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 re-watch from the last resource version
                    self._failed(e)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)

    def _failed(self, e: Exception) -> None:
        if isinstance(e, _ApiError):
            if e.status in (401, 403):
                raise AuthError(f"{e} ({'token rejected' if e.status == 401 else 'check the ClusterRole'})") from None
            self._down()
            self.ctx.logger.warning("%s", e)
        elif isinstance(e, (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError)):
            self._down()
            self.ctx.logger.warning("%s: %s", self.kind, type(e).__name__)
        else:
            raise e


# ---- the plugin ------------------------------------------------------------------------------------


def _sev(table: Mapping[str, str], name: str) -> Severity:
    return Severity.parse(table.get(name) or SEVERITY_DEFAULTS[name])


class KubernetesPlugin(Plugin):
    api = 1
    name = "kubernetes"
    title = "Kubernetes"
    default_interval = 30.0
    secrets = {"token": "Bearer token (only with api_server; in a cluster the ServiceAccount token is used)",
               "kubeconfig_data": "Pasted kubeconfig (YAML; replaces the in-cluster default)"}
    secrets_multiline = ("kubeconfig_data",)
    context_secret = "kubeconfig_data"
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "kubeconfig": {"type": "string", "title": "Kubeconfig file",
                           "description": "Path of a kubeconfig file on the server (token or client certificate); or paste one above",
                           "x-ttywall": {"order": 1, "group": "Connection"}},
            "context": {"type": "string", "title": "Kubeconfig context",
                        "description": "Of the pasted kubeconfig or the file; empty: its current-context",
                        "x-ttywall": {"order": 2, "group": "Connection"}},
            "api_server": {"type": "string", "format": "uri", "title": "API server URL",
                           "description": "https://host:6443; needs the token secret. Empty: in-cluster",
                           "x-ttywall": {"order": 3, "group": "Connection"}},
            "namespaces": {"type": "array", "items": {"type": "string"}, "title": "Only these namespaces",
                           "description": "Empty = all namespaces (needs a ClusterRole)",
                           "x-ttywall": {"order": 4, "group": "Scope"}},
            "exclude_namespaces": {"type": "array", "items": {"type": "string"}, "title": "Ignore these namespaces",
                                   "x-ttywall": {"order": 5, "group": "Scope"}},
            "maintenance_annotation": {"type": "string", "default": "ttywall/maintenance",
                                       "title": "Maintenance annotation",
                                       "description": "Nodes and workloads with this annotation (not 'false') are not problems",
                                       "x-ttywall": {"order": 6, "group": "Problems"}},
            "pending_after": {"type": "integer", "minimum": 0, "default": 300, "title": "Pending after",
                              "description": "Seconds a pod may stay Pending",
                              "x-ttywall": {"order": 7, "group": "Problems", "unit": "s"}},
            "unavailable_after": {"type": "integer", "minimum": 0, "default": 300, "title": "Unavailable after",
                                  "description": "Seconds a workload may have unavailable replicas",
                                  "x-ttywall": {"order": 8, "group": "Problems", "unit": "s"}},
            "oom_window": {"type": "integer", "minimum": 0, "default": 900, "title": "OOMKilled window",
                           "x-ttywall": {"order": 9, "group": "Problems", "unit": "s"}},
            "events": {"type": "boolean", "default": True, "title": "Show Warning events",
                       "description": "Recent Warning events become info items",
                       "x-ttywall": {"order": 10, "group": "Display"}},
            "resync": {"type": "integer", "minimum": 30, "default": 300, "title": "Full re-list every",
                       "x-ttywall": {"order": 11, "unit": "s", "advanced": True}},
            "poll_interval": {"type": "integer", "minimum": 5, "default": 15, "title": "Poll interval",
                              "description": "Seconds between lists of the resources that are not watched",
                              "x-ttywall": {"order": 11, "unit": "s", "advanced": True}},
            "watch_timeout": {"type": "integer", "minimum": 5, "default": 300, "title": "Watch length",
                              "x-ttywall": {"order": 12, "unit": "s", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity overrides",
                         "properties": {k: {"enum": ["ok", "info", "warn", "crit"], "default": d} for k, d in
                                        SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 13, "group": "Problems", "advanced": True}},
        },
    }

    @staticmethod
    def contexts(text: str) -> tuple[list[str], str | None]:
        """Context names and current-context of a pasted kubeconfig (no credentials)."""
        return kubeconfig_contexts(text)

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        if name != "kubeconfig_data":
            return
        tmp: list[str] = []
        try:
            parse_kubeconfig(text, config.get("context"), tmp, None)
        finally:
            for d in tmp:
                for f in Path(d).glob("*"):
                    f.unlink(missing_ok=True)
                Path(d).rmdir()

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self.dirty = asyncio.Event()
        self.annotation = "ttywall/maintenance"
        self._first: dict[str, tuple[Severity, float]] = {}
        self._tmp: list[str] = []

    # -- connection --

    def _endpoint(self, ctx: Context) -> Endpoint:
        cfg = ctx.config
        if cfg.get("kubeconfig"):
            return load_kubeconfig(str(cfg["kubeconfig"]), cfg.get("context"), self._tmp)
        pasted = ctx.secret("kubeconfig_data")
        if pasted:
            return parse_kubeconfig(pasted, cfg.get("context"), self._tmp, None)
        if cfg.get("api_server"):
            tok = ctx.secret("token", required=True)
            assert tok is not None
            return Endpoint(str(cfg["api_server"]).rstrip("/"), lambda: ctx.secret("token", required=True) or "",
                            cfg.get("ca_file"))
        host, port = os.environ.get("KUBERNETES_SERVICE_HOST"), os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        if not host or not Path(SA_DIR, "token").exists():
            raise ValueError("not running in a cluster: paste a kubeconfig or set 'api_server' (+ token)")
        if ":" in host:
            host = f"[{host}]"
        return Endpoint(f"https://{host}:{port}", lambda: _read(f"{SA_DIR}/token"),
                        cfg.get("ca_file") or (f"{SA_DIR}/ca.crt" if Path(SA_DIR, "ca.crt").exists() else None))

    def _cleanup(self) -> None:
        """Remove the private copies of an embedded kubeconfig CA, client certificate and key."""
        for d in self._tmp:
            for f in Path(d).glob("*"):
                f.unlink(missing_ok=True)
            Path(d).rmdir()
        self._tmp.clear()

    async def test(self, ctx: Context) -> str:
        try:
            return await self._test(ctx)
        finally:
            self._cleanup()

    async def _test(self, ctx: Context) -> str:
        ep = self._endpoint(ctx)
        session = ctx.http(**ep.http_options())
        async with session.get(ep.base + "/version", headers=ep.headers()) as r:
            if r.status in (401, 403):
                raise AuthError(f"API server answered HTTP {r.status}")
            if r.status != 200:
                raise ConnectionError(f"API server answered HTTP {r.status}")
            v = await r.json(content_type=None)
        async with session.get(ep.base + "/api/v1/nodes", params={"limit": "1"},
                               headers=ep.headers()) as r:
            if r.status in (401, 403):
                raise AuthError(f"nodes: HTTP {r.status} (check the ClusterRole)")
        return f"connected; Kubernetes {v.get('gitVersion', '?')}"

    async def run(self, ctx: Context) -> None:
        self.annotation = str(ctx.config.get("maintenance_annotation") or "ttywall/maintenance")
        self.dirty = asyncio.Event()
        self._first = {}
        tasks: list[asyncio.Task] = []
        try:
            ep = self._endpoint(ctx)
            namespaces = list(ctx.config.get("namespaces") or [])
            kinds = [k for k in KINDS if k != "events" or ctx.config.get("events", True)]
            wanted: list[tuple[str, str | None]] = []
            for k in kinds:
                wanted += [(k, ns) for ns in namespaces] if KINDS[k][1] and namespaces else [(k, None)]
            inf = [_Informer(self, ctx, ep, k, ns, watch=i < WATCH_BUDGET) for i, (k, ns) in enumerate(wanted)]
            tasks = [asyncio.create_task(i.run(), name=f"k8s:{i.kind}") for i in inf]
            await self._loop(ctx, inf, tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._cleanup()

    async def _loop(self, ctx: Context, inf: list[_Informer], tasks: list[asyncio.Task]) -> None:
        tick = max(0.2, min(ctx.interval / 3, 5.0))
        grace = max(ctx.interval, 2.0)
        last_sig: Any = None
        last_pub = 0.0
        last_keep = time.monotonic()
        synced = False
        while True:
            try:
                await asyncio.wait_for(self.dirty.wait(), tick if synced else 0.1)
            except asyncio.TimeoutError:
                pass
            self.dirty.clear()
            for t in tasks:
                if t.done():
                    t.result()  # raises AuthError / unexpected errors
                    raise RuntimeError("informer stopped")
            mono = time.monotonic()
            down = [i for i in inf if i.down_since is not None]
            if down and mono - min(i.down_since or mono for i in down) > grace:
                raise ConnectionError(f"API server unreachable for {int(mono - min(i.down_since or mono for i in down))}s")
            if not synced:
                synced = all(i.synced.is_set() for i in inf)
                if not synced:
                    continue
            if mono - last_pub < MIN_PUBLISH:
                await asyncio.sleep(MIN_PUBLISH - (mono - last_pub))
            caches = {k: {key: o for i in inf if i.kind == k for key, o in i.cache.items()} for k in KINDS}
            items, facts = evaluate(caches, self._now(), ctx.config, self._first, self.annotation)
            sig = (tuple((i.key, i.severity, i.detail) for i in items), json.dumps(facts, sort_keys=True))
            mono = time.monotonic()
            if sig != last_sig:
                ctx.publish(Snapshot(items=tuple(items), facts=facts))
                last_sig, last_pub, last_keep = sig, mono, mono
            elif not down and mono - last_keep >= ctx.interval / 2:
                ctx.set_status("fresh")
                last_keep = mono


# ---- evaluation (pure: caches in, items and facts out) -----------------------------------------------


def evaluate(caches: Mapping[str, Mapping[Any, Mapping[str, Any]]], now: float, cfg: Mapping[str, Any],
             first: dict[str, tuple[Severity, float]], annotation: str) -> tuple[list[Item], dict[str, Any]]:
    sev_cfg = cfg.get("severity") or {}
    excl = set(cfg.get("exclude_namespaces") or [])
    pending_after = float(cfg.get("pending_after", 300))
    unavail_after = float(cfg.get("unavailable_after", 300))
    oom_window = float(cfg.get("oom_window", 900))
    items: list[Item] = []
    facts: dict[str, Any] = {}
    seen: set[str] = set()

    def S(name: str) -> Severity:
        return _sev(sev_cfg, name)

    def maint(o: Mapping[str, Any]) -> bool:
        v = ((o.get("metadata") or {}).get("annotations") or {}).get(annotation)
        return v is not None and v.strip().lower() not in ("false", "0", "no", "off")

    def add(key: str, title: str, sev: Severity, detail: str, o: Mapping[str, Any], since: float | None = None,
            labels: Mapping[str, str] | None = None) -> None:
        seen.add(key)
        if sev >= Severity.WARN and maint(o):
            sev, detail = Severity.INFO, f"maintenance: {detail}"[:90]
        if sev is not Severity.OK and since is None:
            prev = first.get(key)
            since = prev[1] if prev and prev[0] is sev else now
            first[key] = (sev, since)
        items.append(Item(key, title, sev, detail[:120], since if sev is not Severity.OK else None,
                          labels=labels or {}))

    def meta(o: Mapping[str, Any]) -> Mapping[str, Any]:
        return o.get("metadata") or {}

    def skip(o: Mapping[str, Any]) -> bool:
        return meta(o).get("namespace", "") in excl

    # nodes
    nodes = caches.get("nodes", {})
    ready_n = 0
    for (_, name), n in sorted(nodes.items()):
        conds = {c.get("type"): c for c in (n.get("status") or {}).get("conditions") or []}
        ready = conds.get("Ready", {}).get("status") == "True"
        cordon = bool((n.get("spec") or {}).get("unschedulable"))
        ready_n += ready
        sev, detail = Severity.OK, "Ready"
        since = ts(conds.get("Ready", {}).get("lastTransitionTime"))
        if not ready:
            sev, detail = S("node_notready"), "NotReady" + (f": {conds['Ready'].get('reason')}" if conds.get("Ready") else "")
        else:
            press = [t for t in PRESSURE if conds.get(t, {}).get("status") == "True"]
            if press:
                sev, detail = S("node_pressure"), ", ".join(press)
                since = ts(conds[press[0]].get("lastTransitionTime"))
            elif cordon:
                sev, detail, since = S("cordoned"), "cordoned (SchedulingDisabled)", None
        status = ("Ready" if ready else "NotReady") + (",SchedulingDisabled" if cordon else "")
        roles = ",".join(meta(n).get("roles") or []) or "worker"
        p = f"node/{name}/"
        facts.update({p + "status": status, p + "roles": roles, p + "ready": int(ready), p + "maint": int(maint(n)),
                      p + "version": str((n.get("status") or {}).get("nodeInfo", {}).get("kubeletVersion", "")),
                      p + "created": ts(meta(n).get("creationTimestamp")) or 0.0})
        add(f"node/{name}", name, sev, detail, n, since, {"kind": "Node"})
    facts["nodes/total"], facts["nodes/ready"] = len(nodes), ready_n

    # pods
    counts = {"running": 0, "pending": 0, "failed": 0, "completed": 0, "total": 0}
    for (ns, name), p in sorted(caches.get("pods", {}).items()):
        if skip(p):
            continue
        st = p.get("status") or {}
        phase = st.get("phase", "")
        counts["total"] += 1
        counts[{"Running": "running", "Pending": "pending", "Failed": "failed", "Succeeded": "completed"}.get(phase, "running")] += 1
        if phase == "Succeeded":
            continue
        key, title = f"pod/{ns}/{name}", f"{ns}/{name}"
        labels = {"kind": "Pod", "namespace": ns, "node": (p.get("spec") or {}).get("nodeName", "")}
        found: tuple[Severity, str, float | None] | None = None
        for cs in (st.get("initContainerStatuses") or []) + (st.get("containerStatuses") or []):
            wait = (cs.get("state") or {}).get("waiting") or {}
            reason = wait.get("reason", "")
            if reason == "CrashLoopBackOff":
                cand = (S("crashloop"), f"CrashLoopBackOff ({cs.get('name')}, {cs.get('restartCount', 0)} restarts)", None)
            elif reason in WAITING_IMAGE:
                cand = (S("imagepull"), f"{reason} ({cs.get('name')})", None)
            elif reason in WAITING_CONFIG:
                cand = (S("pod_error"), f"{reason} ({cs.get('name')})", None)
            else:
                term = (cs.get("lastState") or {}).get("terminated") or {}
                fin = ts(term.get("finishedAt"))
                if term.get("reason") == "OOMKilled" and fin and now - fin <= oom_window:
                    cand = (S("oomkilled"), f"OOMKilled ({cs.get('name')})", fin)
                else:
                    continue
            if found is None or cand[0] > found[0]:
                found = cand
        if found is None and phase == "Pending":
            sched = next((c for c in st.get("conditions") or [] if c.get("type") == "PodScheduled"), {})
            t0 = ts(sched.get("lastTransitionTime")) or ts(meta(p).get("creationTimestamp")) or now
            if now - t0 > pending_after:
                found = (S("pending"), f"Pending {fmt_age(now - t0)}: {sched.get('reason') or sched.get('message') or 'not started'}", t0)
        if found is not None:
            add(key, title, found[0], found[1], p, found[2], labels)
    facts.update({f"pods/{k}": v for k, v in counts.items()})

    # workloads
    degraded = 0
    live: set[str] = set()
    wl_total = wl_ok = 0
    for kind, label in (("deployments", "Deployment"), ("statefulsets", "StatefulSet"), ("daemonsets", "DaemonSet")):
        for (ns, name), w in sorted(caches.get(kind, {}).items()):
            if skip(w):
                continue
            st, spec = w.get("status") or {}, w.get("spec") or {}
            if kind == "daemonsets":
                want, ready = int(st.get("desiredNumberScheduled", 0)), int(st.get("numberReady", 0))
            else:
                want, ready = int(spec.get("replicas", 1) if spec.get("replicas") is not None else 1), int(st.get("readyReplicas", 0))
            wl_total += 1
            if ready >= want:
                wl_ok += 1
                continue
            degraded += 1
            key = f"workload/{kind}/{ns}/{name}"
            live.add(key)
            facts[f"workload/{label}/{ns}/{name}/ready"], facts[f"workload/{label}/{ns}/{name}/desired"] = ready, want
            avail = next((c for c in st.get("conditions") or [] if c.get("type") == "Available" and c.get("status") == "False"), None)
            t0 = ts(avail.get("lastTransitionTime")) if avail else None
            prev = first.get(key)
            t0 = t0 or (prev[1] if prev else now)
            first.setdefault(key, (Severity.OK, t0))
            if now - t0 > unavail_after:
                sev = S("workload_down") if ready == 0 and want > 0 else S("workload")
                add(key, f"{ns}/{name}", sev, f"{label} {ready}/{want} ready for {fmt_age(now - t0)}", w, t0,
                    {"kind": label, "namespace": ns})
    facts["workloads/total"], facts["workloads/degraded"], facts["workloads/ok"] = wl_total, degraded, wl_ok

    # jobs and cronjobs
    jobs = caches.get("jobs", {})
    ok_by_owner: dict[tuple[str, str], list[float]] = {}
    for (ns, name), j in jobs.items():
        for o in meta(j).get("ownerReferences") or []:
            if o.get("kind") == "CronJob" and (j.get("status") or {}).get("succeeded"):
                ok_by_owner.setdefault((ns, o.get("name", "")), []).append(ts(meta(j).get("creationTimestamp")) or 0)
    for (ns, name), j in sorted(jobs.items()):
        if skip(j):
            continue
        failed = next((c for c in (j.get("status") or {}).get("conditions") or []
                       if c.get("type") == "Failed" and c.get("status") == "True"), None)
        if not failed:
            continue
        created = ts(meta(j).get("creationTimestamp")) or 0
        if any(created < t for o in meta(j).get("ownerReferences") or [] if o.get("kind") == "CronJob"
               for t in ok_by_owner.get((ns, o.get("name", "")), [])):
            continue  # a later run of the same CronJob succeeded
        add(f"job/{ns}/{name}", f"{ns}/{name}", S("job_failed"), f"Job failed: {failed.get('reason', '')}", j,
            ts(failed.get("lastTransitionTime")), {"kind": "Job", "namespace": ns})
    for (ns, name), c in sorted(caches.get("cronjobs", {}).items()):
        if skip(c) or (c.get("spec") or {}).get("suspend"):
            continue
        period = cron_period(str((c.get("spec") or {}).get("schedule", "")))
        if not period:
            continue
        last = ts((c.get("status") or {}).get("lastSuccessfulTime")) or ts(meta(c).get("creationTimestamp")) or now
        if now - last > 2 * period + 60:
            add(f"cronjob/{ns}/{name}", f"{ns}/{name}", S("cronjob"),
                f"no success for {fmt_age(now - last)} (period {fmt_age(period)})", c, last,
                {"kind": "CronJob", "namespace": ns})

    # pvcs and pdbs
    for (ns, name), v in sorted(caches.get("pvcs", {}).items()):
        if skip(v):
            continue
        phase = (v.get("status") or {}).get("phase")
        if phase == "Lost":
            add(f"pvc/{ns}/{name}", f"{ns}/{name}", S("pvc_lost"), "PersistentVolumeClaim lost", v, None,
                {"kind": "PersistentVolumeClaim", "namespace": ns})
    for (ns, name), d in sorted(caches.get("pdbs", {}).items()):
        if skip(d):
            continue
        st = d.get("status") or {}
        if int(st.get("expectedPods", 0)) > 0 and int(st.get("currentHealthy", 0)) < int(st.get("desiredHealthy", 0)):
            add(f"pdb/{ns}/{name}", f"{ns}/{name}", S("pdb"),
                f"healthy {st.get('currentHealthy', 0)} < required {st.get('desiredHealthy', 0)}", d, None,
                {"kind": "PodDisruptionBudget", "namespace": ns})

    # recent Warning events: information only
    evs = []
    for (ns, name), e in caches.get("events", {}).items():
        t = ts(e.get("lastTimestamp")) or ts(e.get("eventTime")) or ts(meta(e).get("creationTimestamp"))
        if e.get("type") == "Warning" and t and now - t <= EVENT_WINDOW and ns not in excl:
            evs.append((t, ns, name, e))
    for t, ns, name, e in sorted(evs, reverse=True)[:MAX_EVENTS]:
        io = e.get("involvedObject") or {}
        add(f"event/{ns}/{name}", f"{io.get('kind', '')} {ns}/{io.get('name', '')}".strip(), S("event"),
            f"{e.get('reason', '')}: {e.get('message', '')}", {}, t, {"kind": "Event", "namespace": ns})

    for k in [k for k in first if k not in seen and k not in live]:
        first.pop(k, None)  # recovered or deleted: the next occurrence starts a new timer
    return items, facts


# ---- widgets ------------------------------------------------------------------------------------------


class NodesWidget:
    """One row per node: status, roles, kubelet version, age. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        names = sorted({k.split("/")[1] for k in view.facts if k.startswith("node/")})
        if self.max:
            names = names[: self.max]
        if not names:
            notice(canvas, view, "no nodes")
            return
        rows = []
        for n in names:
            g = lambda f, d="": view.facts.get(f"node/{n}/{f}", d)  # noqa: E731
            ok = g("ready", 0) == 1
            status = str(g("status"))
            fg = (C_GREEN if ok else C_RED) if "Scheduling" not in status else C_YELLOW
            if g("maint", 0):
                status += " (maintenance)"
                fg = C_CYAN
            created = float(g("created", 0) or 0)
            rows.append((Cell(n, C_WHITE), Cell(status, fg, not ok), str(g("roles")), str(g("version")),
                         fmt_age(view.now - created) if created else "-"))
        cols = (Column("NAME", 6, 10, max_width=28), Column("STATUS", 6, 9, max_width=34), Column("ROLES", 6, 4, max_width=20),
                Column("VERSION", 7, 3), Column("AGE", 3, 5, "r"))
        draw_table(canvas, cols, rows)


class WorkloadsWidget:
    """Workloads with fewer ready replicas than wanted (all others are counted). Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "workloads/total" not in f:
            notice(canvas, view, "no data")
            return
        bad = sorted({k[len("workload/"):].rsplit("/", 1)[0] for k in f if k.startswith("workload/")
                      and k.endswith("/desired")})
        head = f"{f['workloads/ok']}/{f['workloads/total']} workloads fully ready"
        canvas.text_ellipsis(0, 0, head, canvas.w, C_GREEN if not bad else C_YELLOW, bold=True)
        if not bad or canvas.h < 3:
            return
        rows = []
        for b in bad[: self.max or len(bad)]:
            kind, _, rest = b.partition("/")
            ready, want = f[f"workload/{b}/ready"], f[f"workload/{b}/desired"]
            rows.append((Cell(rest, C_WHITE), kind, Cell(f"{ready}/{want}", C_RED if ready == 0 else C_YELLOW, True)))
        draw_table(canvas.sub(0, 1, canvas.w, canvas.h - 1),
                   (Column("WORKLOAD", 10, 9), Column("KIND", 6, 3, max_width=12), Column("READY", 5, 8, "r")), rows)


class SummaryWidget:
    """Nodes ready, pods by phase, workloads, and the worst problem."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "nodes/total" not in f:
            notice(canvas, view, "no data")
            return
        nt, nr = f["nodes/total"], f["nodes/ready"]
        lines: list[tuple[str, str, int]] = [
            ("nodes", f"{nr}/{nt} ready", C_GREEN if nr == nt else C_RED),
            ("pods", f"{f['pods/running']} running  {f['pods/pending']} pending  {f['pods/failed']} failed",
             C_GREY if not f["pods/pending"] and not f["pods/failed"] else C_YELLOW),
            ("workloads", f"{f['workloads/ok']}/{f['workloads/total']} ready",
             C_GREEN if not f["workloads/degraded"] else C_YELLOW),
            ("problems", f"{len(view.problems)}" if view.problems else "none",
             C_RED if any(i.severity is Severity.CRIT for i in view.items) else C_YELLOW if view.problems else C_GREEN),
        ]
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            x = canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))
            if a == "nodes" and canvas.w - kw - 4 - len(b) >= 10:
                bar(canvas, kw + 4 + len(b), y, min(20, canvas.w - kw - 4 - len(b)), nr / nt if nt else 0.0,
                    C_GREEN if nr == nt else C_RED)


KubernetesPlugin.widgets = {"nodes": NodesWidget, "workloads": WorkloadsWidget, "summary": SummaryWidget,
                            "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
NodesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
WorkloadsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
