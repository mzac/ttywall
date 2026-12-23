"""kubernetes plugin: list + watch with aiohttp (docs/architecture.md 1.1).

One informer per resource kind keeps a slimmed cache of the objects (list, then watch with bookmarks,
re-list on ``410 Gone`` and every ``resync`` seconds). The plugin only ever sends GET requests, never
touches Secrets, and recomputes its problems from the caches (at most four times a second).

A node or workload carrying the maintenance annotation (``ttywall/maintenance`` by default, key
configurable) is never a problem: its problems are shown as ``info`` ("maintenance").

Optional metrics (never needed, never a failure): ``metrics.k8s.io`` (metrics-server) for node and pod CPU and
memory, and the kubelet summary API through the API server (``nodes/proxy`` get) for node disk, network and
uptime (opt-in: ``kubelet_stats``). They are polled every interval; a 403, 404 or 503 only hides the columns and
the widgets say why.
"""

from __future__ import annotations

import asyncio
import fnmatch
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
from typing import Any, Callable, Mapping, Sequence

import aiohttp

from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot,
                                SourceView, TermProfile)
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import GroupRow, MeterCell, group_row
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell,
                                     ProblemsWidget, bar, draw_table, fmt_age, notice, plan_columns, read_since,
                                     write_since)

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
    "event": "info", "pod_failed": "warn", "not_ready": "warn", "restarts": "warn", "terminating": "warn",
}
CPU_KEYS = ("cpu", "memory", "ephemeral-storage", "pods")
UNHEALTHY_CAP = 100  # pods kept in the facts for the pods_unhealthy widget (worst first)
TOP_CAP = 100  # pods kept (per cpu and per memory) for the top_pods widget
NS_CAP = 60  # namespaces kept for the pods_summary widget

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
              "status": {"conditions": _COND, "nodeInfo": {"kubeletVersion": 1, "osImage": 1},
                         "allocatable": {k: 1 for k in CPU_KEYS}, "capacity": {k: 1 for k in CPU_KEYS}}},
    "pods": {"metadata": _META, "spec": {"nodeName": 1},
             "status": {"phase": 1, "reason": 1, "startTime": 1, "conditions": _COND, "containerStatuses": _CSTAT,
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


# node-role labels that name what a node is; any other node-role.kubernetes.io/<x> label is a tag, not a role
STANDARD_ROLES = ("control-plane", "master", "worker", "etcd")


def slim(kind: str, obj: Mapping[str, Any], annotation: str) -> dict[str, Any]:
    out = _pick(obj, _SLIM[kind])
    meta = obj.get("metadata") or {}
    ann = (meta.get("annotations") or {}).get(annotation)
    if ann is not None:
        out.setdefault("metadata", {})["annotations"] = {annotation: str(ann)}
    if kind == "nodes":
        roles = [role for prefix, sep, role in (k.partition("/") for k in (meta.get("labels") or {}))
                 if sep and prefix == "node-role.kubernetes.io"]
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


_SUFFIX = {"n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15,
           "E": 1e18, "Ki": 2.0**10, "Mi": 2.0**20, "Gi": 2.0**30, "Ti": 2.0**40, "Pi": 2.0**50, "Ei": 2.0**60}
_QTY = re.compile(r"^\s*([0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)\s*([A-Za-z]{0,2})\s*$")


def parse_quantity(v: Any) -> float | None:
    """A Kubernetes quantity ("250m", "123456789n", "128Mi", "4") as a float (cores, bytes, count)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = _QTY.match(str(v)) if v is not None else None
    if not m:
        return None
    mult = 1.0 if not m.group(2) else _SUFFIX.get(m.group(2))
    return float(m.group(1)) * mult if mult is not None else None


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


def _node_ready(n: Mapping[str, Any]) -> bool:
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in (n.get("status") or {}).get("conditions") or [])


def _sev(table: Mapping[str, str], name: str) -> Severity:
    return Severity.parse(table.get(name) or SEVERITY_DEFAULTS[name])


RHIST_BUDGET = 8 * 1024  # bytes of JSON (roughly) of restart histories kept in the saved state


class KubernetesPlugin(Plugin):
    api = 1
    name = "kubernetes"
    title = "Kubernetes"
    category = "containers"
    summary = "Nodes, pods and workloads of a Kubernetes cluster."
    keywords = ('k8s', 'pods', 'nodes', 'cluster')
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
            "not_ready_after": {"type": "integer", "minimum": 0, "default": 300, "title": "Not ready after",
                                "description": "Seconds a running pod may be not Ready (or Terminating) before it is a problem",
                                "x-ttywall": {"order": 9, "group": "Problems", "unit": "s"}},
            "restart_threshold": {"type": "integer", "minimum": 0, "default": 5, "title": "Restarts",
                                  "description": "Container restarts within the window that make a pod a problem; 0 = never",
                                  "x-ttywall": {"order": 9, "group": "Problems"}},
            "restart_window": {"type": "integer", "minimum": 60, "default": 3600, "title": "Restart window",
                               "x-ttywall": {"order": 9, "group": "Problems", "unit": "s"}},
            "backup_cronjobs": {"type": "array", "items": {"type": "string"}, "title": "Backup CronJobs",
                                "description": "Patterns of 'namespace/name' (* and ? allowed) for CronJobs that run backups: "
                                               "each is offered to the core backups widget with its last successful run",
                                "x-ttywall": {"order": 9, "group": "Scope"}},
            "backup_warn_age": {"type": "string", "default": "26h", "pattern": r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$",
                                "title": "Backup late (warn)",
                                "description": "A backup CronJob without a successful run for this long is a warning "
                                               "(seconds, or 30m / 26h / 2d; at least its schedule's longest gap + 2h); "
                                               "0 = never a problem",
                                "x-ttywall": {"order": 9, "group": "Scope"}},
            "backup_crit_age": {"type": "string", "default": "50h", "pattern": r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$",
                                "title": "Backup late (critical)",
                                "description": "Same, critical (at least twice the schedule's longest gap + 2h); a CronJob "
                                               "that never succeeded counts from its creation",
                                "x-ttywall": {"order": 9, "group": "Scope"}},
            "pod_namespaces": {"type": "array", "items": {"type": "string"}, "title": "Pod problems: only these namespaces",
                               "description": "Pod problems and the unhealthy-pods widget only look here (empty = all in scope)",
                               "x-ttywall": {"order": 9, "group": "Problems"}},
            "pod_exclude_namespaces": {"type": "array", "items": {"type": "string"},
                                       "title": "Pod problems: ignore these namespaces",
                                       "x-ttywall": {"order": 9, "group": "Problems"}},
            "metrics": {"type": "boolean", "default": True, "title": "Read node and pod metrics",
                        "description": "metrics.k8s.io (metrics-server): CPU and memory. Optional: without it the columns are hidden",
                        "x-ttywall": {"order": 10, "group": "Display"}},
            "kubelet_stats": {"type": "boolean", "default": False, "title": "Read kubelet node statistics",
                              "description": "Disk, network and uptime per node through the API server proxy. Needs get on "
                                             "nodes/proxy, which reaches the whole kubelet API (exec included): opt-in",
                              "x-ttywall": {"order": 10, "group": "Display"}},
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
        self._first_saved: dict[str, Any] = {}
        self._tmp: list[str] = []
        self._rhist: dict[str, list[tuple[float, int]]] = {}
        self._net: dict[str, tuple[float, float, float]] = {}
        self.metrics: dict[str, Any] = {}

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

    @staticmethod
    def _read_rhist(ctx: Context) -> dict[str, list[tuple[float, int]]]:
        """Restart histories saved by an earlier run (a damaged value is ignored): the restart window carries over."""
        raw = ctx.load_state()
        doc = raw.get("restarts") if isinstance(raw, dict) else None
        out: dict[str, list[tuple[float, int]]] = {}
        for k, v in (doc.items() if isinstance(doc, dict) else ()):
            try:
                h = [(float(t), int(n)) for t, n in v if not isinstance(t, bool)]
            except (TypeError, ValueError):
                continue
            if h:
                out[str(k)] = h
        return out

    def _write_rhist(self, ctx: Context) -> None:
        """Keep the histories of pods that restarted inside the window (a pod with only its first sample has
        nothing to carry); pod keys, times and counts only, newest first up to a size budget."""
        doc: dict[str, list[list[float | int]]] = {}
        size = 0
        for k, h in sorted(self._rhist.items(), key=lambda kv: -kv[1][-1][0]):
            if len(h) < 2:
                continue
            size += len(k) + 30 * len(h) + 10
            if size > RHIST_BUDGET:
                break
            doc[k] = [[t, n] for t, n in h]
        doc = dict(sorted(doc.items()))
        if doc != self._first_saved.get("restarts", {}):
            self._first_saved["restarts"] = doc
            # write_since saves the whole dict; when only this changed, save it here
            ctx.save_state(dict(self._first_saved))

    async def run(self, ctx: Context) -> None:
        self.annotation = str(ctx.config.get("maintenance_annotation") or "ttywall/maintenance")
        self.dirty = asyncio.Event()
        self._first = read_since(ctx)  # when an item first had its severity: survives a restart
        self._first_saved = {}
        self._rhist = self._read_rhist(ctx) if int(ctx.config.get("restart_threshold", 5)) else {}
        self._net = {}
        self.server_version = ""
        self.metrics = ({"status": {"nodes": "pending", "pods": "pending", "kubelet": "pending"}}
                        if ctx.config.get("metrics", True) else {})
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
            if ctx.config.get("metrics", True):
                tasks.append(asyncio.create_task(self._metrics_loop(ctx, ep, inf), name="k8s:metrics"))
            tasks.append(asyncio.create_task(self._version_loop(ctx, ep), name="k8s:version"))
            await self._loop(ctx, inf, tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._cleanup()

    async def _version_loop(self, ctx: Context, ep: Endpoint) -> None:
        """Read ``/version`` (read-only, open to every client by system:public-info-viewer) now and then; it is
        optional data: a failure keeps the last value (or none) and is never a source failure."""
        session = ctx.http(**ep.http_options())
        while True:
            st, body = await self._get(ctx, session, ep, "/version")
            v = str(body.get("gitVersion") or "").strip()[:64] if st == "ok" and isinstance(body, dict) else ""
            if v and v != self.server_version:
                self.server_version = v
                self.dirty.set()
            await asyncio.sleep(60 if not self.server_version else 600)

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
            items, facts = evaluate(caches, self._now(), ctx.config, self._first, self.annotation,
                                    self.metrics, self._rhist)
            if self.server_version:
                facts["version"] = self.server_version
            self._write_rhist(ctx)
            write_since(ctx, self._first, self._first_saved)
            sig = (tuple((i.key, i.severity, i.detail) for i in items), facts)
            mono = time.monotonic()
            if sig != last_sig:
                ctx.publish(Snapshot(items=tuple(items), facts=facts))
                last_sig, last_pub, last_keep = sig, mono, mono
            elif not down and mono - last_keep >= ctx.interval / 2:
                ctx.set_status("fresh")
                last_keep = mono


    # -- optional metrics (metrics.k8s.io, kubelet summary): never a failure --

    async def _metrics_loop(self, ctx: Context, ep: Endpoint, inf: list[_Informer]) -> None:
        session = ctx.http(**ep.http_options())
        want_kubelet = bool(ctx.config.get("kubelet_stats", False))
        logged: dict[str, str] = {}
        await asyncio.gather(*(i.synced.wait() for i in inf if i.kind == "nodes"))
        while True:
            names = sorted({n for i in inf if i.kind == "nodes" for (_, n), o in i.cache.items() if _node_ready(o)})
            for gone in set(self._net) - set(names):
                del self._net[gone]
            result: dict[str, Any] = {"status": {}, "nodes": {}, "pods": {}, "kubelet": {}}
            base = "/apis/metrics.k8s.io/v1beta1"
            nss = list(ctx.config.get("namespaces") or [])
            for kind in ("nodes", "pods"):
                paths = [f"{base}/namespaces/{n}/pods" for n in nss] if kind == "pods" and nss else [f"{base}/{kind}"]
                got = [await self._get(ctx, session, ep, pth) for pth in paths]
                sts = [g[0] for g in got]
                result["status"][kind] = "ok" if "ok" in sts else sts[0]
                for o in [o for _, body in got for o in (body or {}).get("items") or []]:
                    m = o.get("metadata") or {}
                    if kind == "nodes":
                        use = o.get("usage") or {}
                        c, mem = parse_quantity(use.get("cpu")), parse_quantity(use.get("memory"))
                        key: Any = m.get("name", "")
                    else:
                        c, mem, key = 0.0, 0.0, (m.get("namespace", ""), m.get("name", ""))
                        for ct in o.get("containers") or []:
                            use = ct.get("usage") or {}
                            c += parse_quantity(use.get("cpu")) or 0.0
                            mem += parse_quantity(use.get("memory")) or 0.0
                    if c is not None and mem is not None:
                        result[kind][key] = (c, mem)
            if want_kubelet and names:
                kst = []
                for n in names:
                    st, body = await self._get(ctx, session, ep, f"/api/v1/nodes/{n}/proxy/stats/summary")
                    kst.append(st)
                    node = (body or {}).get("node") if isinstance(body, dict) else None
                    if st == "ok" and isinstance(node, dict):
                        result["kubelet"][n] = self._kubelet(n, node)
                result["status"]["kubelet"] = ("ok" if "ok" in kst else
                                               kst[0] if len(set(kst)) == 1 else "error")
            else:
                result["status"]["kubelet"] = "off" if not want_kubelet else "pending"
            for k, st in result["status"].items():
                if st != "ok" and logged.get(k) != st:
                    ctx.logger.info("metrics %s: %s (optional; columns hidden)", k, st)
                logged[k] = st
            self.metrics = result
            self.dirty.set()
            slow = any(v in ("denied", "absent", "error") for v in result["status"].values())
            await asyncio.sleep(max(ctx.interval * 3, 1.0) if slow else ctx.interval)

    async def _get(self, ctx: Context, session: aiohttp.ClientSession, ep: Endpoint, path: str
                   ) -> tuple[str, Any]:
        """``(status word, body)``: ok, denied (401/403), absent (404/503), error."""
        try:
            async with session.get(ep.base + path, headers={**ep.headers(), "Accept": "application/json"},
                                   timeout=aiohttp.ClientTimeout(total=20, connect=10)) as r:
                if r.status == 200:
                    return "ok", await r.json(content_type=None)
                return ("denied" if r.status in (401, 403) else "absent" if r.status in (404, 503) else "error"), None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 optional data: a timeout or a bad body is just "error"
            return "error", None

    def _kubelet(self, name: str, node: Mapping[str, Any]) -> dict[str, float]:
        out: dict[str, float] = {}
        fs = node.get("fs") or {}
        if fs.get("capacityBytes"):
            out["disk_used"], out["disk_size"] = float(fs.get("usedBytes") or 0), float(fs["capacityBytes"])
        net = node.get("network") or {}
        ifaces = net.get("interfaces") or ([net] if "rxBytes" in net else [])
        rx = sum(float(i.get("rxBytes") or 0) for i in ifaces)
        tx = sum(float(i.get("txBytes") or 0) for i in ifaces)
        if ifaces:
            now, prev = time.monotonic(), self._net.get(name)
            if prev and now > prev[0] and rx >= prev[1] and tx >= prev[2]:
                out["net_rx"], out["net_tx"] = (rx - prev[1]) / (now - prev[0]), (tx - prev[2]) / (now - prev[0])
            self._net[name] = (now, rx, tx)
        started = ts(node.get("startTime"))
        if started:
            out["started"] = started
        return out


# ---- evaluation (pure: caches in, items and facts out) -----------------------------------------------


def evaluate(caches: Mapping[str, Mapping[Any, Mapping[str, Any]]], now: float, cfg: Mapping[str, Any],
             first: dict[str, tuple[Severity, float]], annotation: str, metrics: Mapping[str, Any] | None = None,
             rhist: dict[str, list[tuple[float, int]]] | None = None) -> tuple[list[Item], dict[str, Any]]:
    sev_cfg = cfg.get("severity") or {}
    excl = set(cfg.get("exclude_namespaces") or [])
    pending_after = float(cfg.get("pending_after", 300))
    unavail_after = float(cfg.get("unavailable_after", 300))
    oom_window = float(cfg.get("oom_window", 900))
    not_ready_after = float(cfg.get("not_ready_after", 300))
    restart_threshold = int(cfg.get("restart_threshold", 5))
    restart_window = float(cfg.get("restart_window", 3600))
    pod_only = set(cfg.get("pod_namespaces") or [])
    pod_excl = set(cfg.get("pod_exclude_namespaces") or [])
    metrics = metrics or {}
    rhist = rhist if rhist is not None else {}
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
        std = [r for r in (meta(n).get("roles") or []) if r in STANDARD_ROLES]  # not every label is a role
        roles = ",".join(std) or "worker"
        tags = ",".join(r for r in (meta(n).get("roles") or []) if r not in STANDARD_ROLES)
        p = f"node/{name}/"
        nst = n.get("status") or {}
        alloc, cap = nst.get("allocatable") or {}, nst.get("capacity") or {}
        for fk, val in (("alloc_cpu", parse_quantity(alloc.get("cpu"))), ("alloc_mem", parse_quantity(alloc.get("memory"))),
                        ("cap_disk", parse_quantity(cap.get("ephemeral-storage"))),
                        ("alloc_pods", parse_quantity(alloc.get("pods")))):
            if val is not None:
                facts[p + fk] = val
        if nst.get("nodeInfo", {}).get("osImage"):
            facts[p + "os"] = str(nst["nodeInfo"]["osImage"])
        use = (metrics.get("nodes") or {}).get(name) if (metrics.get("status") or {}).get("nodes") == "ok" else None
        if use:
            facts[p + "cpu"], facts[p + "mem"] = use
        kub = (metrics.get("kubelet") or {}).get(name) if (metrics.get("status") or {}).get("kubelet") == "ok" else None
        for fk, val in (kub or {}).items():
            facts[p + fk] = val
        facts.update({p + "status": status, p + "roles": roles, p + "tags": tags, p + "ready": int(ready), p + "maint": int(maint(n)),
                      p + "version": str((n.get("status") or {}).get("nodeInfo", {}).get("kubeletVersion", "")),
                      p + "created": ts(meta(n).get("creationTimestamp")) or 0.0})
        add(f"node/{name}", name, sev, detail, n, since, {"kind": "Node"})
    facts["nodes/total"], facts["nodes/ready"] = len(nodes), ready_n
    facts["strip"] = f"{ready_n}/{len(nodes)}"  # ready nodes, for the core strip widget

    # pods
    counts = {"running": 0, "pending": 0, "failed": 0, "completed": 0, "total": 0}
    per_ns: dict[str, int] = {}
    unhealthy: list[tuple[Any, ...]] = []
    live_pods: set[str] = set()
    for (ns, name), p in sorted(caches.get("pods", {}).items()):
        if skip(p):
            continue
        st = p.get("status") or {}
        phase = st.get("phase", "")
        counts["total"] += 1
        counts[{"Running": "running", "Pending": "pending", "Failed": "failed", "Succeeded": "completed"}.get(phase, "running")] += 1
        per_ns[ns] = per_ns.get(ns, 0) + 1
        if phase == "Succeeded":
            continue
        key, title = f"pod/{ns}/{name}", f"{ns}/{name}"
        live_pods.add(key)
        statuses = (st.get("initContainerStatuses") or []) + (st.get("containerStatuses") or [])
        total_restarts = sum(int(cs.get("restartCount", 0) or 0) for cs in statuses)
        recent = 0
        if restart_threshold:  # restarts within the window, from what this process has seen
            h = rhist.setdefault(key, [])
            if not h or h[-1][1] != total_restarts:
                h.append((now, total_restarts))
            while len(h) > 1 and h[1][0] <= now - restart_window:
                h.pop(0)
            recent = total_restarts - h[0][1]
            fins = [ts(((cs.get("lastState") or {}).get("terminated") or {}).get("finishedAt")) for cs in statuses]
            if recent <= 0 and any(f and now - f <= restart_window for f in fins):
                recent = 1
        if (pod_only and ns not in pod_only) or ns in pod_excl:
            continue
        labels = {"kind": "Pod", "namespace": ns, "node": (p.get("spec") or {}).get("nodeName", "")}
        found: tuple[Severity, str, float | None, str] | None = None
        for cs in statuses:
            wait = (cs.get("state") or {}).get("waiting") or {}
            reason = wait.get("reason", "")
            if reason == "CrashLoopBackOff":
                cand = (S("crashloop"), f"CrashLoopBackOff ({cs.get('name')}, {cs.get('restartCount', 0)} restarts)", None, reason)
            elif reason in WAITING_IMAGE:
                cand = (S("imagepull"), f"{reason} ({cs.get('name')})", None, reason)
            elif reason in WAITING_CONFIG:
                cand = (S("pod_error"), f"{reason} ({cs.get('name')})", None, reason)
            else:
                term = (cs.get("lastState") or {}).get("terminated") or {}
                fin = ts(term.get("finishedAt"))
                if term.get("reason") == "OOMKilled" and fin and now - fin <= oom_window:
                    cand = (S("oomkilled"), f"OOMKilled ({cs.get('name')})", fin, "OOMKilled")
                else:
                    continue
            if found is None or cand[0] > found[0]:
                found = cand
        conds = {c.get("type"): c for c in st.get("conditions") or []}
        created = ts(meta(p).get("creationTimestamp")) or 0.0
        if found is None and phase == "Failed":
            owned_by_job = any(o.get("kind") == "Job" for o in meta(p).get("ownerReferences") or [])
            if not owned_by_job:  # a failed Job has its own item
                reason = str(st.get("reason") or "Failed")[:40]
                found = (S("pod_failed"), f"Failed: {reason}", None, reason)
        if found is None and meta(p).get("deletionTimestamp"):
            t0 = ts(meta(p).get("deletionTimestamp")) or now
            over = now - t0  # deletionTimestamp is when the grace period ends: negative while it runs
            found = (S("terminating") if over > not_ready_after else Severity.OK,
                     f"Terminating, {fmt_age(over)} past its grace period" if over > 0 else "Terminating", t0,
                     "Terminating")
        if found is None and phase == "Pending":
            sched = conds.get("PodScheduled", {})
            t0 = ts(sched.get("lastTransitionTime")) or created or now
            why = sched.get("reason") or sched.get("message") if sched.get("status") != "True" else None
            short = "Pending"
            if not why:
                inits = st.get("initContainerStatuses") or []
                done = sum(1 for cs in inits if ((cs.get("state") or {}).get("terminated") or {}).get("reason") == "Completed")
                waits = [((cs.get("state") or {}).get("waiting") or {}).get("reason") for cs in statuses]
                waits = [w for w in waits if w]
                if inits and done < len(inits):
                    short = why = f"Init:{done}/{len(inits)}"
                elif waits:
                    short = why = str(waits[0])[:30]
            found = (S("pending") if now - t0 > pending_after else Severity.OK,
                     f"Pending {fmt_age(now - t0)}: {why or 'not started'}", t0, short)
        if found is None and phase == "Unknown":
            t0 = ts(conds.get("Ready", {}).get("lastTransitionTime")) or created or now
            found = (S("not_ready") if now - t0 > not_ready_after else Severity.OK,
                     f"phase Unknown for {fmt_age(now - t0)} (node lost?)", t0, "Unknown")
        if found is None and phase == "Running" and conds.get("Ready", {}).get("status") == "False":
            t0 = ts(conds["Ready"].get("lastTransitionTime")) or created or now
            found = (S("not_ready") if now - t0 > not_ready_after else Severity.OK,
                     f"Not ready for {fmt_age(now - t0)}", t0, "NotReady")
        if found is None and restart_threshold and recent >= restart_threshold:
            found = (S("restarts"), f"{recent} restarts in {fmt_age(restart_window)}", None, "Restarts")
        if found is None:
            continue
        sev = found[0]
        if sev > Severity.OK:
            add(key, title, sev, found[1], p, found[2], labels)
        cstat = st.get("containerStatuses") or []  # READY counts app containers, as kubectl does
        unhealthy.append((-int(sev), created, ns, name, found[3], sev.label, total_restarts, labels["node"],
                          f"{sum(1 for cs in cstat if cs.get('ready'))}/{len(cstat)}", found[1]))
    unhealthy.sort()
    for _, created, ns, name, short, sev_l, restarts, node, ready, detail in unhealthy[:UNHEALTHY_CAP]:
        up = f"unh/{ns}/{name}/"
        facts.update({up + "reason": short, up + "sev": sev_l, up + "restarts": restarts, up + "created": created,
                      up + "node": node, up + "ready": ready, up + "detail": detail[:100]})
    for k in [k for k in rhist if k not in live_pods]:
        del rhist[k]
    for ns, n in sorted(per_ns.items(), key=lambda kv: (-kv[1], kv[0]))[:NS_CAP]:
        facts[f"pods/ns/{ns}"] = n
    facts["pods/unhealthy"] = sum(1 for u in unhealthy if u[0] < 0)  # problems; the rest are in their grace period
    facts["pods/starting"] = len(unhealthy) - facts["pods/unhealthy"]
    facts.update({f"pods/{k}": v for k, v in counts.items()})

    # top pods by metrics.k8s.io usage (the largest of each, nothing else is kept)
    pm = (metrics.get("pods") or {}) if (metrics.get("status") or {}).get("pods") == "ok" else {}
    pm = {k: v for k, v in pm.items() if k[0] not in excl}
    keep = set(sorted(pm, key=lambda k: -pm[k][0])[:TOP_CAP]) | set(sorted(pm, key=lambda k: -pm[k][1])[:TOP_CAP])
    for (ns, name) in sorted(keep):
        facts[f"top/{ns}/{name}/cpu"], facts[f"top/{ns}/{name}/mem"] = pm[(ns, name)]
    mst = metrics.get("status") or {}
    facts["metrics/nodes"], facts["metrics/pods"] = mst.get("nodes", "off"), mst.get("pods", "off")
    facts["metrics/kubelet"] = mst.get("kubelet", "off")

    # workloads
    degraded = 0
    live: set[str] = set()
    wl_total = wl_ok = 0
    per_kind: dict[str, list[int]] = {}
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
            pk = per_kind.setdefault(kind, [0, 0])
            pk[0] += 1
            if ready >= want:
                wl_ok += 1
                pk[1] += 1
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
    for kind, (tot, okc) in per_kind.items():
        facts[f"{kind}/total"], facts[f"{kind}/ok"] = tot, okc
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
    # CronJobs that run backups get a backup item below instead of the generic "no success" one (one problem per job)
    patterns = [str(x).lower() for x in cfg.get("backup_cronjobs") or () if str(x).strip()]

    def is_backup(ns: str, name: str) -> bool:
        return any(fnmatch.fnmatchcase(f"{ns}/{name}".lower(), pat) for pat in patterns)

    for (ns, name), c in sorted(caches.get("cronjobs", {}).items()):
        if skip(c) or (c.get("spec") or {}).get("suspend") or is_backup(ns, name):
            continue
        period = cron_period(str((c.get("spec") or {}).get("schedule", "")))
        if not period:
            continue
        last = ts((c.get("status") or {}).get("lastSuccessfulTime")) or ts(meta(c).get("creationTimestamp")) or now
        if now - last > 2 * period + 60:
            add(f"cronjob/{ns}/{name}", f"{ns}/{name}", S("cronjob"),
                f"no success for {fmt_age(now - last)} (period {fmt_age(period)})", c, last,
                {"kind": "CronJob", "namespace": ns})

    # CronJobs that run backups, for the core backups widget (render/backupswidget.py)
    if patterns:
        def _age(key: str, default: float) -> float:
            m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", str(cfg.get(key, default)))
            return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)] if m else default

        # the same limits as the backups widget's defaults; the widget measures the age itself and ignores this
        # severity, so a late backup is one problem (here) and one box state (there), never counted twice. A job
        # that runs less often than daily gets at least its schedule's longest gap (+2h) before it is late
        bk_warn, bk_crit = _age("backup_warn_age", 26 * 3600.0), _age("backup_crit_age", 50 * 3600.0)
        for (ns, name), c in sorted(caches.get("cronjobs", {}).items()):
            if skip(c) or not is_backup(ns, name):
                continue
            period = cron_period(str((c.get("spec") or {}).get("schedule", ""))) or 0.0
            warn = max(bk_warn, period + 7200) if bk_warn else 0.0
            crit = max(bk_crit, 2 * period + 7200) if bk_crit else 0.0
            last = ts((c.get("status") or {}).get("lastSuccessfulTime"))
            base = last or ts(meta(c).get("creationTimestamp")) or now
            age = max(0.0, now - base)
            sev = Severity.CRIT if crit and age >= crit else Severity.WARN if warn and age >= warn else Severity.OK
            add(f"backup/{ns}/{name}", f"{ns}/{name}", sev,
                (f"backup late: last success {fmt_age(age)} ago" if last else f"backup late: no success in {fmt_age(age)}")
                if sev is not Severity.OK else
                f"last success {fmt_age(now - last)} ago" if last else "no successful run yet", c, None,
                {"backup": f"{ns}/{name}", "backup_judged": "1", "backup_last_ok": f"{last:.0f}" if last else ""})

    # pvcs and pdbs
    facts["pvcs/total"] = facts["pvcs/bound"] = 0
    for (ns, name), v in sorted(caches.get("pvcs", {}).items()):
        if skip(v):
            continue
        phase = (v.get("status") or {}).get("phase")
        facts["pvcs/total"] = facts.get("pvcs/total", 0) + 1
        facts["pvcs/bound"] = facts.get("pvcs/bound", 0) + (phase == "Bound")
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


def _node_status(view: SourceView, n: str) -> tuple[str, int, bool]:
    g = lambda f, d="": view.facts.get(f"node/{n}/{f}", d)  # noqa: E731
    ok = g("ready", 0) == 1
    status = str(g("status"))
    fg = (C_GREEN if ok else C_RED) if "Scheduling" not in status else C_YELLOW
    if g("maint", 0):
        status += " (maintenance)"
        fg = C_CYAN
    return status, fg, not ok


def _names(view: SourceView, prefix: str = "node/") -> list[str]:
    return sorted({k.split("/")[1] for k in view.facts if k.startswith(prefix)})


def _hb(v: float) -> str:
    """Bytes (or bytes/s) with a binary unit, one decimal at most: 7.2G, 512M, 1.5K."""
    for div, suf in ((2.0**40, "T"), (2.0**30, "G"), (2.0**20, "M"), (2.0**10, "K")):
        if abs(v) >= div:
            n = v / div
            return (f"{n:.0f}" if abs(n) >= 100 else f"{n:.1f}".rstrip("0").rstrip(".")) + suf
    return f"{v:.0f}B"


def _hb_short(v: float) -> str:
    """Like ``_hb`` with a decimal only below 10 (``42M``, not ``42.9M``): at most five cells, so ``rx/tx`` fits
    in 11 cells and is never cut."""
    t = _hb(v)
    if "." in t and abs(float(t[:-1])) >= 10:
        t = f"{float(t[:-1]):.0f}{t[-1]}"
    return t


_VERSION_CORE = re.compile(r"v?\d+\.\d+(?:\.\d+)?")


def _short_version(v: str) -> str:
    """A kubelet version longer than ``VERSION_WANT`` without its distribution suffix: ``v1.31.4+k3s1`` and
    ``v1.30.2-eks-1552ad0`` become ``v1.31.4`` and ``v1.30.2``; other text is left as it is."""
    if len(v) <= VERSION_WANT:
        return v
    m = _VERSION_CORE.match(v)
    return m.group(0) if m else v


def _cores(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if v < 10 else f"{v:.0f}"


def _pct_fg(pct: float, warn: float, crit: float) -> int:
    return C_RED if pct >= crit else C_YELLOW if pct >= warn else C_GREEN


_METRIC_WORDS = {"denied": "denied by RBAC", "absent": "not available", "error": "not answering",
                 "pending": "loading", "off": "turned off"}


def _metric_hints(view: SourceView, cpu: bool = True, kubelet: bool = True) -> list[str]:
    f, out = view.facts, []
    if cpu and f.get("metrics/nodes", "off") not in ("ok", "off"):
        out.append("CPU/MEM: metrics.k8s.io " + _METRIC_WORDS.get(str(f.get("metrics/nodes", "off")), "unavailable")
                   + (" (needs metrics-server and get/list on metrics.k8s.io)" if f.get("metrics/nodes") in ("denied", "absent") else ""))
    if kubelet and f.get("metrics/kubelet", "off") not in ("ok", "off"):
        out.append("DISK/NET/UPTIME: kubelet stats " + _METRIC_WORDS.get(str(f.get("metrics/kubelet", "off")), "unavailable")
                   + (" (needs get on nodes/proxy)" if f.get("metrics/kubelet") in ("denied", "absent") else ""))
    return out


ROLE_LABELS_SCHEMA = {"type": "array", "items": {"type": "string"}, "default": []}


def _role_text(view: SourceView, node: str, labels: Sequence[str]) -> str:
    """The standard roles of a node, then those of its other ``node-role.kubernetes.io/<x>`` labels that the
    widget option ``role_labels`` names."""
    roles = str(view.facts.get(f"node/{node}/roles") or "")
    tags = set(str(view.facts.get(f"node/{node}/tags") or "").split(","))
    extra = [t for t in labels if t in tags]
    return ",".join([roles, *extra]) if roles and extra else roles


GROUP_BY_SCHEMA = {"enum": ["role", "none"], "default": "role",
                   "description": "Group the nodes under a row per role, when the box has room for it"}


def _role_groups(view: SourceView, names: Sequence[str], room: int) -> list[tuple[GroupRow, list[str]]]:
    """The nodes by their standard roles, control plane first, each with its heading; empty (no grouping) when
    there is one role only, every node has its own, or ``room`` lines cannot hold all headings and nodes."""
    by: dict[str, list[str]] = {}
    for n in names:
        by.setdefault(str(view.facts.get(f"node/{n}/roles") or "worker"), []).append(n)
    if len(by) < 2 or len(by) == len(names) or len(by) + len(names) > room:
        return []
    out = []
    for role in sorted(by, key=lambda r: ("control-plane" not in r and "master" not in r, r)):
        members = by[role]
        down = sum(_node_status(view, n)[2] for n in members)
        text = f"{len(members)} node{'s' if len(members) != 1 else ''}" + (f", {down} not ready" if down else "")
        out.append((GroupRow(role, text, C_YELLOW if down else C_DIM), members))
    return out


@dataclass(frozen=True)
class Meter:
    fraction: float
    full: str
    short: str
    fg: int


def _draw_meter(canvas: Canvas, x: int, y: int, w: int, m: Meter, full: bool, text_w: int) -> None:
    """Bar plus text (percent right-aligned, values after it left-aligned, so the columns line up);
    ``full`` and ``text_w`` are the same for every row of a column."""
    text = m.full.ljust(text_w) if full else m.short.rjust(text_w)
    bw = w - len(text) - 1
    if bw >= 3:
        bar(canvas, x, y, bw, m.fraction, m.fg)
        canvas.text(x + bw + 1, y, text, m.fg, bold=m.fg in (C_RED, C_YELLOW), max_w=w - bw - 1)
    else:
        canvas.text_ellipsis(x, y, m.short, w, m.fg, bold=m.fg in (C_RED, C_YELLOW))


BAR_WANT = 14  # bar width node_usage asks for before the text columns (STATUS, ROLES) grow past their minimum
NET_WANT = 11  # NET RX/TX: the longest ``_hb_short`` pair ("1023M/1023M"); usual values take 8-9 cells
SHORT_HEADERS_BELOW = 200  # node_usage boxes narrower than this use NET, VER and UP as headers
VERSION_WANT = 8  # VERSION: "v1.31.10"; longer versions lose their suffix (``_short_version``)


def _stretch_meters(plan: list[tuple[int, int]], cols: Sequence[Column], width: int,
                    gap: int) -> list[tuple[int, int]]:
    """Share the width the table does not need among its bar columns (CPU, MEM, DISK), so the bars grow with the
    box (at most 40 cells more per column)."""
    spare = width - sum(w for _, w in plan) - gap * max(0, len(plan) - 1)
    bars = [i for i, _ in plan if cols[i].title in ("CPU", "MEM", "DISK")]
    if spare <= 0 or not bars:
        return plan
    each, extra = divmod(min(spare, 40 * len(bars)), len(bars))
    grow = {i: each + (1 if k < extra else 0) for k, i in enumerate(bars)}
    return [(i, w + grow.get(i, 0)) for i, w in plan]


class NodeUsageWidget:
    """One row per node in long form: status, role, CPU / memory / disk as bars with numbers, network rate,
    kubelet version, uptime and age. The usage columns need metrics.k8s.io (CPU, memory) and the kubelet summary
    through ``nodes/proxy`` (disk, network, uptime); they are hidden when the cluster does not answer and a
    hint names what is missing. The bars and columns use the width of the box. When there is room the nodes are
    grouped under a row per role (the ROLES column then goes, unless ``role_labels`` adds to it). Options:
    ``max``, ``warn`` and ``crit`` (percent, colours of the bars), ``roles`` (false hides roles), ``group_by``
    (``role`` or ``none``)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1}, "warn": {"type": "number", "default": 75},
        "roles": {"type": "boolean", "default": True}, "crit": {"type": "number", "default": 90},
        "role_labels": ROLE_LABELS_SCHEMA, "group_by": GROUP_BY_SCHEMA}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.roles = bool(o.get("roles", True))
        self.role_labels = [str(x) for x in o.get("role_labels") or []]
        self.max = int(o["max"]) if o.get("max") else None
        self.group = self.roles and o.get("group_by", "role") == "role"
        self.warn, self.crit = float(o.get("warn", 75)), float(o.get("crit", 90))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        names = _names(view)
        if self.max:
            names = names[: self.max]
        if not names:
            notice(canvas, view, "no nodes")
            return
        hints = _metric_hints(view)
        nh = len(hints) if canvas.h >= 4 + len(hints) else 1 if hints and canvas.h >= 4 else 0
        body = canvas.sub(0, 0, canvas.w, canvas.h - nh) if nh else canvas
        g = lambda n, k: f.get(f"node/{n}/{k}")  # noqa: E731
        w = self

        def cpu(n: str) -> Any:
            u, a = g(n, "cpu"), g(n, "alloc_cpu")
            if u is None or not a:
                return "-"
            pct = u / a * 100
            return Meter(u / a, f"{pct:3.0f}% {_cores(u)}/{_cores(a)}c", f"{pct:3.0f}%", _pct_fg(pct, w.warn, w.crit))

        def mem(n: str) -> Any:
            u, a = g(n, "mem"), g(n, "alloc_mem")
            if u is None or not a:
                return "-"
            pct = u / a * 100
            return Meter(u / a, f"{pct:3.0f}% {_hb(u)}/{_hb(a)}", f"{pct:3.0f}%", _pct_fg(pct, w.warn, w.crit))

        def disk(n: str) -> Any:
            u, a = g(n, "disk_used"), g(n, "disk_size")
            if u is None or not a:
                return "-"
            pct = u / a * 100
            return Meter(u / a, f"{pct:3.0f}% {_hb(u)}/{_hb(a)}", f"{pct:3.0f}%", _pct_fg(pct, w.warn, w.crit))

        def net(n: str) -> str:
            rx, tx = g(n, "net_rx"), g(n, "net_tx")
            return "-" if rx is None or tx is None else f"{_hb_short(rx)}/{_hb_short(tx)}"

        def up(n: str) -> str:
            t = g(n, "started")
            return fmt_age(view.now - t) if t else "-"

        def age(n: str) -> str:
            t = float(g(n, "created") or 0)
            return fmt_age(view.now - t) if t else "-"

        def ver(n: str) -> str:
            return _short_version(str(g(n, "version") or "-"))

        def role(n: str) -> str:
            return _role_text(view, n, w.role_labels)

        def status(n: str) -> Cell:
            t, fg, bold = _node_status(view, n)
            return Cell(t.replace("SchedulingDisabled", "Cordoned"), fg, bold)  # nodes and details keep the full text

        have = lambda key: any(f.get(f"node/{n}/{key}") is not None for n in names)  # noqa: E731
        groups = _role_groups(view, names, body.h - 1) if self.group else []
        indent = "  " if groups else ""
        short = body.w < SHORT_HEADERS_BELOW  # shorter headers hand their cells to the bars
        spec: list[tuple[Column, Callable[[str], Any]]] = [
            (Column("NAME", 6 + len(indent), 10, max_width=24 + len(indent)), lambda n: Cell(indent + n, C_WHITE)),
            (Column("STATUS", 6, 9, max_width=34), status),
        ]
        if self.roles and (not groups or self.role_labels):
            spec.append((Column("ROLES", 6, 5, max_width=18), role))
        if have("cpu"):
            spec.append((Column("CPU", 9, 8, max_width=BAR_WANT + 16), cpu))
        if have("mem"):
            spec.append((Column("MEM", 9, 8, max_width=BAR_WANT + 16), mem))
        if have("disk_used"):
            spec.append((Column("DISK", 9, 6, max_width=BAR_WANT + 16), disk))
        if have("net_rx"):
            spec.append((Column("NET" if short else "NET RX/TX", 9, 4, max_width=NET_WANT), net))
        spec.append((Column("VER" if short else "VERSION", 7, 2, max_width=VERSION_WANT), ver))
        if have("started"):
            spec.append((Column("UP" if short else "UPTIME", 4 if short else 6, 3, "r"), up))  # 4: "400d" stays whole
        spec.append((Column("AGE", 5, 3, "r"), age))  # 5: "1400d" stays whole
        cols = tuple(c for c, _ in spec)
        if groups:
            names = [n for _, members in groups for n in members]
        cells: list[Any] = [[fn(n) for _, fn in spec] for n in names]
        text_rows = [[" " * (BAR_WANT + 1 + len(c.full)) if isinstance(c, Meter) else c for c in r] for r in cells]
        plan = plan_columns(cols, text_rows, body.w)
        gap = 2
        plan = _stretch_meters(plan, cols, body.w, gap)
        x = 0
        for i, cw in plan:
            t = cols[i].title
            body.text_ellipsis(x, 0, t.rjust(cw) if cols[i].align == "r" else t, cw, C_DIM, bold=True)
            x += cw + gap
        room = body.h - 1
        if groups:  # they all fit (see _role_groups): each heading goes before its nodes
            it = iter(cells)
            cells = [r for head, members in groups for r in [head, *(next(it) for _ in members)]]
        shown = cells
        if len(cells) > room:
            keep_n = max(0, room - 1) if room >= 2 else room
            shown = cells[:keep_n]
        meters: dict[int, tuple[bool, int]] = {}
        for i, cw in plan:
            ms = [r[i] for r in shown if not isinstance(r, GroupRow) and isinstance(r[i], Meter)]
            if ms:
                full = cw >= max(len(m.full) for m in ms) + 7
                meters[i] = (full, max(len(m.full if full else m.short) for m in ms))
        y = 1
        for r in shown:
            if isinstance(r, GroupRow):
                group_row(body, y, r)
                y += 1
                continue
            x = 0
            for i, cw in plan:
                c = r[i]
                if isinstance(c, Meter):
                    _draw_meter(body, x, y, cw, c, *meters[i])
                elif isinstance(c, Cell):
                    body.text_ellipsis(x, y, c.text, cw, c.fg, bold=c.bold)
                else:
                    t = str(c)
                    body.text_ellipsis(x, y, t.rjust(cw) if cols[i].align == "r" else t, cw, C_GREY)
                x += cw + gap
            y += 1
        if len(shown) < len(cells) and y < body.h:
            body.text_ellipsis(0, y, f"+{len(cells) - len(shown)} more", body.w, C_DIM)
        for k, hint in enumerate(hints[:nh]):
            canvas.text_ellipsis(0, canvas.h - nh + k, hint, canvas.w, C_DIM)


class NodesWidget:
    """One row per node: status, roles, kubelet version, age. Options: ``max``; ``long: true`` shows the node
    usage form (see ``node_usage``)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1}, "long": {"type": "boolean", "default": False},
        "roles": {"type": "boolean", "default": True}, "role_labels": ROLE_LABELS_SCHEMA,
        "group_by": GROUP_BY_SCHEMA, "warn": {"type": "number", "default": 75},
        "crit": {"type": "number", "default": 90}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.roles = bool(o.get("roles", True))
        self.role_labels = [str(x) for x in o.get("role_labels") or []]
        self.max = int(o["max"]) if o.get("max") else None
        self.group = self.roles and o.get("group_by", "role") == "role"
        self.long = NodeUsageWidget(o) if o.get("long") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if self.long:
            self.long.render(view, canvas, caps)
            return
        names = _names(view)
        if self.max:
            names = names[: self.max]
        if not names:
            notice(canvas, view, "no nodes")
            return
        groups = _role_groups(view, names, canvas.h - 1) if self.group else []
        indent = "  " if groups else ""

        def row(n: str) -> tuple[Any, ...]:
            g = lambda f, d="": view.facts.get(f"node/{n}/{f}", d)  # noqa: E731
            status, fg, bold = _node_status(view, n)
            created = float(g("created", 0) or 0)
            return (Cell(indent + n, C_WHITE), Cell(status, fg, bold), _role_text(view, n, self.role_labels),
                    str(g("version")), fmt_age(view.now - created) if created else "-")

        cols = (Column("NAME", 6 + len(indent), 10, max_width=28 + len(indent)), Column("STATUS", 6, 9, max_width=34),
                Column("ROLES", 6, 4, max_width=20), Column("VERSION", 7, 3), Column("AGE", 5, 5, "r"))
        hide = not self.roles or bool(groups and not self.role_labels)  # the group rows name the roles
        if hide:
            cols = tuple(c for c in cols if c.title != "ROLES")

        def cut(n: str) -> tuple[Any, ...]:
            r = row(n)
            return r[:2] + r[3:] if hide else r

        rows: list[Any] = [cut(n) for n in names] if not groups else \
            [r for head, members in groups for r in [head, *map(cut, members)]]
        draw_table(canvas, cols, rows)


_SEV_FG = {"crit": (C_RED, True), "warn": (C_YELLOW, True), "ok": (C_GREY, False)}
_SEV_RANK = {"crit": 0, "warn": 1, "ok": 2}


def _ns_filter(o: Mapping[str, Any]) -> Callable[[str], bool]:
    only, excl = set(o.get("namespaces") or []), set(o.get("exclude_namespaces") or [])
    return lambda ns: (not only or ns in only) and ns not in excl


_NS_OPTIONS = {"namespaces": {"type": "array", "items": {"type": "string"}},
               "exclude_namespaces": {"type": "array", "items": {"type": "string"}}}


class PodsUnhealthyWidget:
    """Pods that are not Running and Ready: namespace/pod, reason, ready, restarts, age, node. Worst first;
    grey rows are not a problem yet (still inside their grace period). Options: ``max``, ``namespaces``,
    ``exclude_namespaces``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1}, **_NS_OPTIONS}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = dict(options or {})
        self.max = int(o["max"]) if o.get("max") else None
        self.ns_ok = _ns_filter(o)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "pods/total" not in f:
            notice(canvas, view, "no data")
            return
        ents = []
        for k in f:
            if k.startswith("unh/") and k.endswith("/reason"):
                _, ns, name, _ = k.split("/")
                if self.ns_ok(ns):
                    g = lambda x, p=f"unh/{ns}/{name}/": f.get(p + x)  # noqa: E731 (bound now, not late)
                    ents.append((_SEV_RANK.get(str(g("sev")), 2), float(g("created") or 0), ns, name, g))
        ents.sort(key=lambda e: e[:4])
        if not ents:
            canvas.text_ellipsis(0, 0, f"all {f['pods/total']} pods healthy", canvas.w, C_GREEN, bold=True)
            return
        rows = []
        for _, created, ns, name, g in ents[: self.max or len(ents)]:
            fg, bold = _SEV_FG.get(str(g("sev")), (C_GREY, False))
            rows.append((Cell(f"{ns}/{name}", C_WHITE), Cell(str(g("reason")), fg, bold), str(g("ready")),
                         str(g("restarts")), fmt_age(view.now - created) if created else "-", str(g("node") or "-")))
        top = 0
        if canvas.h >= 6:
            worst = ents[0][4]("sev")
            bad = sum(1 for e in ents if e[0] < 2)
            head = f"{bad} unhealthy of {f['pods/total']} pods" + (f", {len(ents) - bad} starting" if len(ents) > bad else "")
            canvas.text_ellipsis(0, 0, head, canvas.w, _SEV_FG.get(str(worst), (C_GREEN, False))[0] if bad else C_GREEN,
                                 bold=True)
            top = 1
        cols = (Column("POD", 12, 10, max_width=48), Column("REASON", 8, 9, max_width=22), Column("READY", 5, 5),
                Column("RESTARTS", 8, 4, "r"), Column("AGE", 5, 6, "r"), Column("NODE", 6, 2, max_width=20))
        draw_table(canvas.sub(0, top, canvas.w, canvas.h - top), cols, rows)


BAR_CAP = 48  # widest bar of top_pods / pods_summary: on a wide box a longer one only looks striped


def _mid_cut(text: str, w: int) -> str:
    """``text`` in ``w`` cells, cut in the middle (``ns/pod…suffix``) so the end, with the pod hash, stays."""
    if w <= 0:
        return ""
    if len(text) <= w:
        return text
    if w < 5:
        return text[:w]
    tail = (w - 1) // 2
    return text[: w - 1 - tail] + "\u2026" + text[len(text) - tail:]


def _k8s_meter_row(canvas: Canvas, y: int, name: str, fraction: float, text: str, fg: int, name_w: int,
                   val_w: int) -> None:
    """``name  ████░░░░  value``: the value column is reserved first (it is never cut), then the bar (at least
    6 cells, at most ``BAR_CAP``), then the name, which gives way in the middle. A box too narrow for a
    value and three cells of name shows the name only."""
    if y < 0 or y >= canvas.h or canvas.w <= 0:
        return
    vw = max(len(text), val_w)
    avail = canvas.w - vw - 1  # what the name and the bar share
    if avail >= 13:
        nw = min(name_w, avail - 7)  # the bar keeps 6 cells, the name gives way
        bw = min(BAR_CAP, avail - nw - 1)
    elif avail >= 3:
        nw, bw = avail, 0
    else:
        nw, bw, vw = canvas.w, 0, 0
    canvas.text(0, y, _mid_cut(name, nw), C_WHITE, max_w=nw)
    x = nw + 1
    if bw:
        bar(canvas, x, y, bw, fraction, fg)
        x += bw + 1
    if vw:
        canvas.text_ellipsis(x, y, text.rjust(vw), vw, fg, bold=fg in (C_RED, C_YELLOW))


class TopPodsWidget:
    """The pods using most CPU or memory (metrics.k8s.io), bars and values. Options: ``by`` (``cpu`` or
    ``memory``), ``max``, ``namespaces``, ``exclude_namespaces``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "by": {"enum": ["cpu", "memory"], "default": "cpu"}, "max": {"type": "integer", "minimum": 1, "default": 10},
        **_NS_OPTIONS}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = dict(options or {})
        self.mem = o.get("by") == "memory"
        self.max = int(o.get("max") or 10)
        self.ns_ok = _ns_filter(o)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "pods/total" not in f:
            notice(canvas, view, "no data")
            return
        st = f.get("metrics/pods", "off")
        if st != "ok":
            notice(canvas, view, "pod metrics: metrics.k8s.io " + _METRIC_WORDS.get(str(st), "unavailable"))
            if canvas.h >= 3 and st in ("denied", "absent"):
                canvas.text_ellipsis(0, 2, "needs metrics-server and get/list on metrics.k8s.io pods", canvas.w, C_DIM)
            return
        field = "mem" if self.mem else "cpu"
        pods = []
        for k in f:
            if k.startswith("top/") and k.endswith("/" + field):
                _, ns, name, _ = k.split("/")
                if self.ns_ok(ns):
                    pods.append((float(f[k]), ns, name))
        pods.sort(key=lambda p: (-p[0], p[1], p[2]))
        pods = pods[: self.max]
        if not pods:
            notice(canvas, view, "no pod metrics")
            return
        y = 0
        if canvas.h >= 4:
            canvas.text_ellipsis(0, 0, f"TOP PODS BY {'MEMORY' if self.mem else 'CPU'}", canvas.w, C_DIM, bold=True)
            y = 1
        top = pods[0][0] or 1.0
        label = (lambda v: _hb(v)) if self.mem else (lambda v: f"{v * 1000:.0f}m" if v < 1 else f"{v:.2f}")
        name_w = max(len(f"{ns}/{n}") for _, ns, n in pods)
        val_w = max(len(label(v)) for v, _, _ in pods)
        for v, ns, n in pods:
            if y >= canvas.h:
                break
            _k8s_meter_row(canvas, y, f"{ns}/{n}", v / top, label(v), C_CYAN, name_w, val_w)
            y += 1


class PodsSummaryWidget:
    """Pods by phase and pods per namespace as horizontal bars (largest namespaces). Options: ``max``
    (namespaces shown, default 8), ``exclude_namespaces``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "default": 8},
        "exclude_namespaces": {"type": "array", "items": {"type": "string"}}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = dict(options or {})
        self.max = int(o.get("max") or 8)
        self.ns_ok = _ns_filter({"exclude_namespaces": o.get("exclude_namespaces")})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "pods/total" not in f:
            notice(canvas, view, "no data")
            return
        x = 0
        for label, key, fg in (("running", "pods/running", C_GREEN), ("pending", "pods/pending", C_YELLOW),
                               ("failed", "pods/failed", C_RED), ("done", "pods/completed", C_GREY)):
            n = int(f.get(key, 0))
            text = f"{label} {n}"
            if x + len(text) > canvas.w and x:
                break
            canvas.text_ellipsis(x, 0, text, canvas.w - x, fg if n else C_DIM, bold=bool(n) and fg in (C_RED, C_YELLOW))
            x += len(text) + 2
        if canvas.h < 3:
            return
        nss = sorted(((int(v), k.split("/", 2)[2]) for k, v in f.items()
                      if k.startswith("pods/ns/") and self.ns_ok(k.split("/", 2)[2])), key=lambda t: (-t[0], t[1]))
        total = f"{f['pods/total']} pods in {len(nss)} namespaces"
        canvas.text_ellipsis(0, 1, total, canvas.w, C_DIM, bold=True)
        if not nss:
            return
        top = nss[0][0] or 1
        shown = nss[: min(self.max, canvas.h - 2)]
        name_w = max(len(n) for _, n in shown)
        val_w = max(len(str(c)) for c, _ in shown)
        for y, (c, n) in enumerate(shown, 2):
            _k8s_meter_row(canvas, y, n, c / top, str(c), C_CYAN, name_w, val_w)


class WorkloadsWidget:
    """Workloads with fewer ready replicas than wanted (all others are counted), with a ready meter; grouped by
    namespace when there are several and the box has room. Options: ``max``."""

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
        shown = bad[: self.max or len(bad)]
        by: dict[str, list[str]] = {}
        for b in shown:
            by.setdefault(b.split("/")[1], []).append(b)
        grouped = 1 < len(by) < len(shown) and len(by) + len(shown) <= canvas.h - 2  # head and column titles

        def row(b: str) -> tuple[Any, ...]:
            kind, _, rest = b.partition("/")
            ready, want = f[f"workload/{b}/ready"], f[f"workload/{b}/desired"]
            name = "  " + rest.partition("/")[2] if grouped else rest
            return (Cell(name, C_WHITE), kind,
                    MeterCell(f"{ready}/{want}", C_RED if ready == 0 else C_YELLOW, True, ready / want if want else 0.0))

        rows: list[Any] = [row(b) for b in shown] if not grouped else \
            [r for ns in sorted(by) for r in [GroupRow(ns, f"{len(by[ns])} degraded"), *map(row, by[ns])]]
        draw_table(canvas.sub(0, 1, canvas.w, canvas.h - 1),
                   (Column("WORKLOAD", 10, 9), Column("KIND", 6, 3, max_width=12), Column("READY", 5, 8)), rows)


class SummaryWidget:
    """Nodes ready, pods by phase, workloads, and the worst problem; the shares have meters when there is room."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "nodes/total" not in f:
            notice(canvas, view, "no data")
            return
        nt, nr = f["nodes/total"], f["nodes/ready"]
        unh = int(f.get("pods/unhealthy", 0))
        meters: dict[str, float] = {"nodes": nr / nt if nt else 0.0}  # label -> share of the lines with a meter
        if f["workloads/total"]:
            meters["workloads"] = f["workloads/ok"] / f["workloads/total"]
        # (label, text, colour, optional): optional lines go first when the box is short
        lines: list[tuple[str, str, int, bool]] = [
            ("nodes", f"{nr}/{nt} ready", C_GREEN if nr == nt else C_RED, False),
            ("pods", f"{f['pods/running']} running  {f['pods/pending']} pending  {f['pods/failed']} failed",
             C_GREY if not f["pods/pending"] and not f["pods/failed"] else C_YELLOW, False),
            ("unhealthy", f"{unh} pods" if unh else "none", C_YELLOW if unh else C_GREEN, True),
            ("workloads", f"{f['workloads/ok']}/{f['workloads/total']} ready",
             C_GREEN if not f["workloads/degraded"] else C_YELLOW, False),
        ]
        kinds = [f"{lab} {f[k + '/ok']}/{f[k + '/total']}" for k, lab in
                 (("deployments", "deploy"), ("statefulsets", "sts"), ("daemonsets", "ds")) if f.get(k + "/total")]
        if kinds:
            lines.append(("available", "  ".join(kinds), C_GREEN if all(
                f[k + "/ok"] == f[k + "/total"] for k in ("deployments", "statefulsets", "daemonsets")
                if f.get(k + "/total")) else C_YELLOW, True))
        if f.get("pvcs/total"):
            meters["pvcs"] = f["pvcs/bound"] / f["pvcs/total"]
            lines.append(("pvcs", f"{f['pvcs/bound']}/{f['pvcs/total']} bound",
                          C_GREEN if f["pvcs/bound"] == f["pvcs/total"] else C_YELLOW, True))
        cpu_u = [f[f"node/{n}/cpu"] for n in _names(view) if f.get(f"node/{n}/cpu") is not None]
        if f.get("metrics/nodes") == "ok" and cpu_u:
            ns_ = _names(view)
            cu, ca = sum(f[f"node/{n}/cpu"] for n in ns_ if f.get(f"node/{n}/cpu") is not None), sum(
                f.get(f"node/{n}/alloc_cpu", 0) for n in ns_ if f.get(f"node/{n}/cpu") is not None)
            mu, ma = sum(f[f"node/{n}/mem"] for n in ns_ if f.get(f"node/{n}/mem") is not None), sum(
                f.get(f"node/{n}/alloc_mem", 0) for n in ns_ if f.get(f"node/{n}/mem") is not None)
            if ca:
                meters["cpu"] = cu / ca
                lines.append(("cpu", f"{cu / ca * 100:.0f}%  {_cores(cu)}/{_cores(ca)} cores", _pct_fg(cu / ca * 100, 75, 90), True))
            if ma:
                meters["memory"] = mu / ma
                lines.append(("memory", f"{mu / ma * 100:.0f}%  {_hb(mu)}/{_hb(ma)}", _pct_fg(mu / ma * 100, 75, 90), True))
        elif f.get("metrics/nodes", "off") != "off":
            lines.append(("metrics", "API " + _METRIC_WORDS.get(str(f.get("metrics/nodes", "off")), "unavailable"), C_DIM, True))
        lines.append(("problems", f"{len(view.problems)}" if view.problems else "none",
                      C_RED if any(i.severity is Severity.CRIT for i in view.items) else C_YELLOW if view.problems else C_GREEN,
                      False))
        drop = len(lines) - canvas.h
        for idx in range(len(lines) - 1, -1, -1):
            if drop <= 0:
                break
            if lines[idx][3]:
                del lines[idx]
                drop -= 1
        kw = max(len(a) for a, _, _, _ in lines)
        bx = kw + 4 + max((len(b) for a, b, _, _ in lines if a in meters), default=0)  # the meters line up
        if canvas.w - bx < 10:  # too narrow for the column of meters: the nodes line keeps its own
            meters = {"nodes": meters["nodes"]}
            bx = kw + 4 + max(len(b) for a, b, _, _ in lines if a == "nodes")
        bw = min(20, canvas.w - bx)
        for y, (a, b, fg, _) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))
            if a in meters and bw >= 10:
                bar(canvas, bx, y, bw, meters[a], fg if fg != C_GREY else C_GREEN)


KubernetesPlugin.widgets = {"nodes": NodesWidget, "node_usage": NodeUsageWidget, "workloads": WorkloadsWidget,
                            "summary": SummaryWidget, "problems": ProblemsWidget, "pods_unhealthy": PodsUnhealthyWidget,
                            "top_pods": TopPodsWidget, "pods_summary": PodsSummaryWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
NodesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
NodeUsageWidget.size_hints = SizeHints((48, 8), (120, 16), None, "both")
PodsUnhealthyWidget.size_hints = SizeHints((40, 6), (100, 14), None, "both")
TopPodsWidget.size_hints = SizeHints((32, 6), (60, 12), (100, 24), "both")
PodsSummaryWidget.size_hints = SizeHints((32, 6), (50, 12), (100, 24), "both")
WorkloadsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
