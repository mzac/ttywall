"""talos plugin: node, service, etcd and volume health of a Talos Linux cluster through ``talosctl`` (docs/plugins/talos.md).

``talosctl`` is run as a subprocess with a **fixed allow-list of read commands**, always the same shape::

    talosctl --talosconfig <file> --nodes <node> [--endpoints <ep>] get <resource> -o json

with ``<resource>`` one of :data:`ALLOWED_RESOURCES`. Every command line is checked by :func:`check_argv` right before
it runs; anything else (``reboot``, ``reset``, ``apply-config``, ``upgrade``, ``get secrets``, extra flags, ...) is
refused with :class:`ForbiddenCommand` and never executed. The talosconfig is a file mounted from a secret (only
its path is passed) or a pasted one stored as a write-only secret: that one is parsed for its context names and
node list and written to a private temporary file (0600, in a 0700 directory) only for the duration of one
``talosctl`` call.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, notice)

# COSI resources the plugin may read (design 1.1). Nothing else, ever.
ALLOWED_RESOURCES = ("machinestatus", "services", "members", "etcdmembers", "addressstatus", "volumestatus", "extensions")
# Resources that may be streamed with ``--watch``: a change on them wakes the poll (the poll still reads the data).
WATCH_RESOURCES = ("machinestatus", "services", "volumestatus")
WATCH_GRACE = 2.0  # seconds after a stream starts in which the initial documents are not changes
WATCH_DEBOUNCE = 1.0  # seconds a burst of changes is collected before one poll
WATCH_RESTART = 10.0  # seconds before a stream that ended is started again
WATCH_RESTART_MAX = 300.0  # a stream that keeps ending quickly is retried less and less often, up to this
WATCH_STABLE = 60.0  # a stream that ran this long counts as healthy: the next restart waits WATCH_RESTART again
BINARY_PATTERN = r"^(talosctl|/[^\x00]*/talosctl)$"
NODE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,252}$"
NODE_RE = re.compile(NODE_PATTERN)  # an address or host name; never starts with '-'
MAX_OUTPUT = 4 * 1024 * 1024
MAX_PARALLEL = 2
SUMMARY_FORMAT = 1
SUMMARY_MAX = 16 * 1024 * 1024
SEVERITY_DEFAULTS = {"node_unreachable": "crit", "stage": "warn", "not_ready": "warn", "service": "warn",
                     "etcd_member": "crit", "drift": "warn", "volume": "warn", "vip": "crit"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
TRANSIENT_STAGES = {"booting", "installing", "upgrading", "rebooting", "shutting down", "resetting", "maintenance"}


class ForbiddenCommand(Exception):
    """The command line is not on the allow-list; it is never executed."""


class TalosctlError(Exception):
    """talosctl failed for a reason other than credentials."""


def build_argv(binary: str, config: str, node: str, resource: str, endpoint: str | None = None,
               watch: bool = False) -> list[str]:
    argv = [binary, "--talosconfig", config, "--nodes", node]
    if endpoint:
        argv += ["--endpoints", endpoint]
    argv += ["get", resource] + (["--watch"] if watch else []) + ["-o", "json"]
    check_argv(argv, binary)
    return argv


def check_argv(argv: Sequence[Any], binary: str) -> None:
    """Raise :class:`ForbiddenCommand` unless ``argv`` is exactly an allowed read command for ``binary``."""
    if not isinstance(argv, (list, tuple)):
        raise ForbiddenCommand("not an argument list")
    a = list(argv)
    if not all(isinstance(x, str) for x in a) or len(a) not in (9, 10, 11, 12):
        raise ForbiddenCommand("unexpected shape")
    if a[0] != binary or not re.fullmatch(BINARY_PATTERN, binary):
        raise ForbiddenCommand("the program must be talosctl")
    if a[1] != "--talosconfig" or a[3] != "--nodes":
        raise ForbiddenCommand("unexpected prefix")
    cfg, node, rest = a[2], a[4], a[5:]
    if not cfg or cfg.startswith("-") or "\x00" in cfg:
        raise ForbiddenCommand("bad config path")
    if not NODE_RE.fullmatch(node):
        raise ForbiddenCommand("bad node")
    if rest[0] == "--endpoints":
        if len(rest) < 6 or not NODE_RE.fullmatch(rest[1]):
            raise ForbiddenCommand("bad endpoint")
        rest = rest[2:]
    # ``get <resource> -o json`` or the read-only stream ``get <resource> --watch -o json`` (watched: WATCH_RESOURCES)
    if len(rest) == 5 and rest[2] == "--watch" and rest[1] in WATCH_RESOURCES:
        rest = rest[:2] + rest[3:]
    if len(rest) != 4 or rest[0] != "get" or rest[1] not in ALLOWED_RESOURCES or rest[2:] != ["-o", "json"]:
        raise ForbiddenCommand(f"not an allowed read command: {' '.join(rest)[:40]}")


def parse_documents(text: str) -> list[dict[str, Any]]:
    """``talosctl get -o json`` prints one JSON document per resource, concatenated (not an array)."""
    dec, i, out = json.JSONDecoder(), 0, []
    text = text.strip()
    while i < len(text):
        obj, j = dec.raw_decode(text, i)
        if not isinstance(obj, dict):
            raise ValueError("not a resource")
        out.append(obj)
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def _spec(d: Mapping[str, Any]) -> Mapping[str, Any]:
    s = d.get("spec")
    return s if isinstance(s, dict) else {}


def _id(d: Mapping[str, Any]) -> str:
    return str((d.get("metadata") or {}).get("id") or "")


_AUTH_HINTS = ("unauthenticated", "permissiondenied", "permission denied", "certificate has expired",
               "unknown authority", "bad certificate", "not authorized", "expired")
_NET_HINTS = ("connection refused", "deadline exceeded", "i/o timeout", "no route", "unavailable", "unreachable",
              "connection reset", "no such host", "eof")


def parse_talosconfig(text: str) -> dict[str, Any]:
    """A talosconfig as a mapping; errors never quote the file."""
    import yaml

    try:
        doc = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        raise ValueError(f"talosconfig is not valid YAML (line {mark.line + 1 if mark else '?'})") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("contexts"), dict) or not doc["contexts"]:
        raise ValueError("not a talosconfig (no 'contexts' mapping)")
    return doc


def talosconfig_with_context(text: str, context: Any) -> str:
    """``text`` unchanged, or re-written with ``context`` as its default; validates the whole thing."""
    import yaml

    doc = parse_talosconfig(text)
    if context and context != doc.get("context"):
        if context not in doc["contexts"]:
            raise ValueError(f"the talosconfig has no context {str(context)[:60]!r}")
        doc["context"] = context
        return yaml.safe_dump(doc, default_flow_style=False)
    if not doc.get("context") or doc["context"] not in doc["contexts"]:
        if len(doc["contexts"]) == 1:
            doc["context"] = next(iter(doc["contexts"]))
            return yaml.safe_dump(doc, default_flow_style=False)
        raise ValueError("the talosconfig has no usable default context: choose one")
    return text


class TalosPlugin(Plugin):
    api = 1
    name = "talos"
    title = "Talos Linux"
    category = "containers"
    summary = "Nodes and services of a Talos Linux cluster (talosctl)."
    keywords = ('talosctl', 'kubernetes', 'os')
    requires = ("talosctl",)
    default_interval = 30.0
    secrets: Mapping[str, str] = {"talosconfig": "Pasted talosconfig (YAML; or give the path of a mounted file)"}
    secrets_multiline = ("talosconfig",)
    context_secret = "talosconfig"
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "talosconfig_path": {"type": "string", "title": "talosconfig file",
                                 "description": "Path of a mounted talosconfig (a Kubernetes Secret volume, without subPath "
                                                "so that renewals arrive); only talosctl reads it. Or paste one above",
                                 "x-ttywall": {"order": 1, "group": "Connection"}},
            "context": {"type": "string", "title": "talosconfig context",
                        "description": "Of the pasted talosconfig; empty: its own default context",
                        "x-ttywall": {"order": 2, "group": "Connection"}},
            "nodes": {"type": "array", "items": {"type": "string", "pattern": NODE_PATTERN}, "title": "Nodes",
                      "description": "One per line: node IP addresses or host names, as talosctl --nodes takes them. "
                                     "Empty: the pasted talosconfig's nodes (else its endpoints)",
                      "x-ttywall": {"order": 3, "group": "Connection"}},
            "endpoints": {"type": "array", "items": {"type": "string", "pattern": NODE_PATTERN}, "maxItems": 1, "title": "Endpoint",
                          "description": "Optional single endpoint to talk through (default: the talosconfig's; overrides the file)",
                          "x-ttywall": {"order": 4, "group": "Connection", "advanced": True}},
            "binary": {"type": "string", "default": "talosctl", "pattern": BINARY_PATTERN, "title": "talosctl binary",
                       "description": "talosctl, or an absolute path ending in /talosctl (no other program can be chosen "
                                      "here: which executables run is not something the web interface decides)",
                       "x-ttywall": {"order": 5, "group": "Connection", "advanced": True}},
            "summary_path": {"type": "string", "pattern": "^/.*\\.json$", "maxLength": 512,
                             "title": "Sidecar summary file",
                             "description": "Absolute path of the JSON summary written by the `ttywall talos-sidecar` "
                                            "container (shared emptyDir, /run/talos/summary.json). When set, no talosctl "
                                            "runs here and no credential is needed in this container",
                             "x-ttywall": {"order": 5, "group": "Connection", "advanced": True}},
            "summary_max_age": {"type": "integer", "minimum": 10, "default": 120, "title": "Summary maximum age",
                                "description": "Older than this the source fails (the sidecar is stuck or gone)",
                                "x-ttywall": {"order": 5, "group": "Connection", "unit": "s", "advanced": True}},
            "vip": {"type": "string", "title": "API virtual IP",
                    "description": "Control plane VIP (192.0.2.10); a problem if no control plane node holds it",
                    "x-ttywall": {"order": 6, "group": "Problems"}},
            "volume_warn": {"type": "number", "default": 85, "title": "Volume usage warning",
                            "x-ttywall": {"order": 7, "group": "Problems", "unit": "%"}},
            "command_timeout": {"type": "integer", "minimum": 2, "default": 20, "title": "Command timeout",
                                "x-ttywall": {"order": 8, "group": "Connection", "unit": "s", "advanced": True}},
            "watch": {"type": "boolean", "default": False, "title": "Watch for changes",
                      "description": "Also stream machine status, services and volumes with talosctl get --watch (read "
                                     "only): a change polls at once; the regular poll stays as the fallback. One long "
                                     "talosctl per node and resource; ignored with a sidecar summary",
                      "x-ttywall": {"order": 8, "group": "Connection", "advanced": True}},
            "slow_every": {"type": "integer", "minimum": 1, "default": 10, "title": "Slow resources every",
                           "description": "Extensions change rarely: read them every N polls",
                           "x-ttywall": {"order": 9, "group": "Connection", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 10, "group": "Problems", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._polls = 0
        self._ext: dict[str, list[str]] = {}

    # -- the talosconfig -------------------------------------------------------------------------------------

    @staticmethod
    def contexts(text: str) -> tuple[list[str], str | None]:
        """Context names and the default context of a pasted talosconfig (no credentials)."""
        doc = parse_talosconfig(text)
        cur = doc.get("context")
        return sorted(str(k) for k in (doc.get("contexts") or {})), (str(cur) if cur else None)

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        if name != "talosconfig":
            return
        text = talosconfig_with_context(text, config.get("context"))
        doc = parse_talosconfig(text)
        c = doc["contexts"][doc["context"]]
        if not isinstance(c, dict) or not (c.get("endpoints") or config.get("endpoints")):
            raise ValueError("the talosconfig context has no endpoints")

    def _pasted(self, ctx: Context) -> str | None:
        """The pasted talosconfig, with the chosen context made the default; None if a file path is used."""
        if ctx.config.get("talosconfig_path") or ctx.config.get("summary_path"):
            return None
        text = ctx.secret("talosconfig")
        if not text:
            raise ValueError("no talosconfig: paste one or give the path of a mounted file")
        return talosconfig_with_context(text, ctx.config.get("context"))

    def _nodes(self, ctx: Context) -> list[str]:
        nodes = [str(n) for n in ctx.config.get("nodes") or []]
        if nodes or ctx.config.get("summary_path"):
            return nodes
        text = self._pasted(ctx)
        if text is not None:
            doc = parse_talosconfig(text)
            c = (doc.get("contexts") or {}).get(doc.get("context")) or {}
            nodes = [str(n) for n in (c.get("nodes") or c.get("endpoints") or [])]
            bad = [n for n in nodes if not NODE_RE.fullmatch(n)]
            if bad:
                raise ValueError("the talosconfig lists a node that is not an address or host name")
        if not nodes:
            raise ValueError("no nodes: list them, or paste a talosconfig that names them")
        return nodes

    # -- running talosctl ------------------------------------------------------------------------------------

    async def _run(self, ctx: Context, node: str, resource: str) -> list[dict[str, Any]]:
        cfg = ctx.config
        binary = str(cfg.get("binary") or "talosctl")
        pasted = self._pasted(ctx)
        tmp: str | None = None
        try:
            if pasted is None:
                config = str(cfg["talosconfig_path"])
                if not Path(config).is_file():
                    raise ValueError("the talosconfig file is not readable (check the mounted secret)")
            else:
                d = tempfile.mkdtemp(prefix="ttywall-talos-")  # 0700
                tmp = d
                config = os.path.join(d, "talosconfig")
                fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(pasted)
            return await self._talosctl(ctx, binary, config, node, resource)
        finally:
            if tmp is not None:
                Path(tmp, "talosconfig").unlink(missing_ok=True)
                try:
                    Path(tmp).rmdir()
                except OSError:
                    pass

    async def _talosctl(self, ctx: Context, binary: str, config: str, node: str, resource: str) -> list[dict[str, Any]]:
        cfg = ctx.config
        ep = (cfg.get("endpoints") or [None])[0]
        argv = build_argv(binary, config, node, resource, ep)  # raises ForbiddenCommand for anything else
        timeout = float(cfg.get("command_timeout", 20))
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env={"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": "/nonexistent"})
        except FileNotFoundError:
            raise ValueError(f"talosctl not found ({binary!r}); install it or set the binary option") from None
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise TalosctlError(f"talosctl {resource} timed out after {int(timeout)}s on {node}") from None
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            raise
        if proc.returncode != 0:
            low = err.decode("utf-8", "replace").lower()
            if any(h in low for h in _AUTH_HINTS):
                raise AuthError("the talosconfig was rejected (expired, wrong CA or the role cannot read "
                                f"{resource}); renew the Talos ServiceAccount credential and use role os:reader")
            if any(h in low for h in _NET_HINTS):
                raise TalosctlError(f"node {node} unreachable")
            raise TalosctlError(f"talosctl exited {proc.returncode} for {resource} on {node}")  # stderr is not quoted
        if len(out) > MAX_OUTPUT:
            raise ValueError("talosctl output too large")
        try:
            return parse_documents(out.decode("utf-8", "replace"))
        except ValueError:
            raise ValueError(f"unexpected talosctl output for {resource}") from None

    # -- watching (talosctl get <resource> --watch: read-only COSI stream) --------------------------------------

    async def collect(self, ctx: Context):  # type: ignore[override]
        if not ctx.config.get("watch") or ctx.config.get("summary_path"):
            async for snap in super().collect(ctx):
                yield snap
            return
        wake = asyncio.Event()
        tasks = [asyncio.ensure_future(self._watch(ctx, n, r, wake))
                 for n in self._nodes(ctx) for r in WATCH_RESOURCES]
        try:
            while True:
                wake.clear()
                yield await self.poll(ctx)
                try:
                    await asyncio.wait_for(wake.wait(), ctx.interval)
                    await asyncio.sleep(WATCH_DEBOUNCE)  # collect a burst into one poll
                except asyncio.TimeoutError:
                    pass
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _watch(self, ctx: Context, node: str, resource: str, wake: asyncio.Event) -> None:
        """Keep one ``get <resource> --watch`` stream per node; set ``wake`` on every change (never raises).
        A stream that ends quickly (node down, credential rejected: the poll reports those) is restarted with a
        doubling delay, so a broken node does not start three talosctl every 10 s."""
        delay = WATCH_RESTART
        while True:
            started = time.monotonic()
            try:
                await self._watch_once(ctx, node, resource, wake)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001  a stream that cannot start is only a missing speed-up: the poll reports
                pass
            delay = WATCH_RESTART if time.monotonic() - started >= WATCH_STABLE else min(delay * 2, WATCH_RESTART_MAX)
            await asyncio.sleep(delay)

    async def _watch_once(self, ctx: Context, node: str, resource: str, wake: asyncio.Event) -> None:
        cfg = ctx.config
        binary = str(cfg.get("binary") or "talosctl")
        pasted = self._pasted(ctx)
        tmp: str | None = None
        proc = None
        try:
            if pasted is None:
                config = str(cfg["talosconfig_path"])
            else:
                tmp = tempfile.mkdtemp(prefix="ttywall-talos-")
                config = os.path.join(tmp, "talosconfig")
                fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(pasted)
            argv = build_argv(binary, config, node, resource, (cfg.get("endpoints") or [None])[0], watch=True)
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env={"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": "/nonexistent"})
            assert proc.stdout is not None
            started, buf, dec = time.monotonic(), "", json.JSONDecoder()
            while True:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    return
                if tmp is not None:  # talosctl has read the pasted credential: keep no copy on disk while streaming
                    Path(tmp, "talosconfig").unlink(missing_ok=True)
                buf += chunk.decode("utf-8", "replace")
                if len(buf) > MAX_OUTPUT:
                    return
                buf = buf.lstrip()
                while buf:
                    try:
                        _, j = dec.raw_decode(buf)
                    except ValueError:
                        break  # an incomplete document: wait for more
                    buf = buf[j:].lstrip()
                    if time.monotonic() - started >= WATCH_GRACE:
                        wake.set()
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            if tmp is not None:
                Path(tmp, "talosconfig").unlink(missing_ok=True)
                try:
                    Path(tmp).rmdir()
                except OSError:
                    pass

    # -- collecting ------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        if ctx.config.get("summary_path"):
            nodes, data, members, etcd = self._read_summary(ctx)
        else:
            nodes = self._nodes(ctx)
            slow = self._polls % int(ctx.config.get("slow_every", 10)) == 0
            self._polls += 1

            async def one(node: str, res: str) -> list[dict[str, Any]]:
                return await self._run(ctx, node, res)

            nodes, data, members, etcd = await self.gather_resources(nodes, one, slow, bool(ctx.config.get("vip")))
        for n, d in data.items():
            if "extensions" in d:
                self._ext[n] = sorted(f"{_id(e)}:{_spec(e).get('metadata', {}).get('version', '')}" for e in d["extensions"])
        try:
            return self._build(ctx, nodes, data, members, etcd)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected talosctl output ({type(e).__name__})") from None

    async def gather_resources(self, nodes: list[str], run: Callable[[str, str], Any], slow: bool, want_addr: bool
                      ) -> tuple[list[str], dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        """Read every allowed resource through ``run(node, resource)``: the raw documents, per node (used by
        :meth:`poll` and by the sidecar, which writes them to the summary file)."""
        sem = asyncio.Semaphore(MAX_PARALLEL)

        async def one(node: str, res: str) -> list[dict[str, Any]]:
            async with sem:
                return await run(node, res)

        async def node_data(node: str) -> dict[str, Any]:
            names = ["machinestatus", "services", "volumestatus"] + (["extensions"] if slow or node not in self._ext else []) \
                + (["addressstatus"] if want_addr else [])
            res = await asyncio.gather(*(one(node, r) for r in names), return_exceptions=True)
            out: dict[str, Any] = {}
            for r, v in zip(names, res):
                if isinstance(v, (AuthError, ValueError, asyncio.CancelledError, ForbiddenCommand)):
                    raise v
                if isinstance(v, BaseException):
                    return {"error": str(v)}
                out[r] = v
            return out

        results = await asyncio.gather(*(node_data(n) for n in nodes), return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException):
                raise r
        data = dict(zip(nodes, results))
        if all("error" in d for d in data.values()):
            raise ConnectionError(f"no Talos node answered ({len(nodes)} tried)")
        members: list[dict[str, Any]] = []
        for n in nodes:  # the cluster roster (discovery): from the first node that answers
            if "error" in data[n]:
                continue
            try:
                members = await one(n, "members")
            except TalosctlError:
                continue
            if members:
                break
        cp_hosts = {str(_spec(m).get("hostname")) for m in members if str(_spec(m).get("machineType")) == "controlplane"}
        # etcd membership is a per-node resource (`EtcdMembers`, id "local", spec.memberID): read it on every
        # reachable node that runs etcd (an etcd service, or the control plane role in the roster)
        etcd_nodes = [n for n in nodes if "error" not in data[n] and (
            any(_id(s) == "etcd" for s in data[n]["services"]) or n in cp_hosts or any(
                n in (_spec(m).get("addresses") or []) for m in members if str(_spec(m).get("machineType")) == "controlplane"))]

        async def etcd_of(n: str) -> list[dict[str, Any]] | None:
            try:
                return await one(n, "etcdmembers")
            except TalosctlError:
                return None  # this node stopped answering: its node item says so

        etcd = dict(zip(etcd_nodes, await asyncio.gather(*(etcd_of(n) for n in etcd_nodes))))
        return nodes, data, members, etcd

    # -- the sidecar's summary file --------------------------------------------------------------------------

    def _read_summary(self, ctx: Context) -> tuple[list[str], dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        """The file the sidecar writes (``ttywall talos-sidecar``): no talosctl, no credential in this process."""
        path = Path(str(ctx.config["summary_path"]))
        try:
            if path.stat().st_size > SUMMARY_MAX:
                raise ValueError("the sidecar summary is too large")
            doc = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            raise ConnectionError("the sidecar summary does not exist yet (is the sidecar running?)") from None
        except (OSError, json.JSONDecodeError):
            raise ConnectionError("the sidecar summary is not readable") from None
        if not isinstance(doc, dict) or doc.get("format") != SUMMARY_FORMAT:
            raise ValueError("the sidecar summary has an unknown format (sidecar and server versions differ)")
        gen = doc.get("generated")
        age = self._now() - (float(gen) if isinstance(gen, (int, float)) else 0.0)
        max_age = float(ctx.config.get("summary_max_age", 120))
        err = doc.get("error")
        if isinstance(err, dict):  # the sidecar could not collect: same classes as a failed talosctl run
            msg = str(err.get("message") or "the sidecar could not read the cluster")[:200]
            if err.get("kind") == "auth":
                raise AuthError(msg)
            raise ConnectionError(msg)
        if age > max_age:
            raise ConnectionError(f"the sidecar summary is {int(age)} s old (limit {int(max_age)} s); is the sidecar stuck?")
        nodes = [str(n) for n in doc.get("nodes") or []]
        want = [str(n) for n in ctx.config.get("nodes") or []]
        if want:
            nodes = [n for n in want if n in nodes] or nodes
        data = doc.get("data")
        if not nodes or not isinstance(data, dict) or not all(isinstance(data.get(n), dict) for n in nodes):
            raise ValueError("the sidecar summary lists no nodes")
        etcd = doc.get("etcd") if isinstance(doc.get("etcd"), dict) else {}
        members = doc.get("members") if isinstance(doc.get("members"), list) else []
        return nodes, data, members, etcd

    # -- evaluation ------------------------------------------------------------------------------------------

    def _build(self, ctx: Context, nodes: list[str], data: Mapping[str, Mapping[str, Any]], members: list[dict[str, Any]],
               etcd: Mapping[str, list[dict[str, Any]] | None]) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        items: list[Item] = []
        facts: dict[str, Any] = {"nodes": len(nodes), "nodes_reachable": 0}
        vol_warn = float(cfg.get("volume_warn", 85))
        roster: dict[str, dict[str, str]] = {}  # node entry -> {hostname, role, version}
        for m in members:
            s = _spec(m)
            ver = re.search(r"\(?(v?\d+\.\d+\.\d+[^)\s]*)", str(s.get("operatingSystem") or ""))
            info = {"hostname": str(s.get("hostname") or _id(m)), "role": str(s.get("machineType") or ""),
                    "version": ver.group(1) if ver else ""}
            for n in nodes:
                if n == info["hostname"] or n in (s.get("addresses") or []):
                    roster[n] = info
        versions = Counter(m["version"] for m in (roster.values() if roster else []) if m["version"])
        ext_sets = Counter(tuple(self._ext[n]) for n in nodes if n in self._ext and "error" not in data[n])
        top_ext = ext_sets.most_common(1)[0] if ext_sets else None
        for n in nodes:
            d = data[n]
            labels = {"host": n, "kind": "node"}
            info = roster.get(n, {})
            if "error" in d:
                items.append(Item(f"node/{n}", n, Severity.parse(sev["node_unreachable"]), str(d["error"])[:80], labels=labels))
                facts[f"node/{n}/reachable"] = 0
                continue
            facts["nodes_reachable"] += 1
            facts[f"node/{n}/reachable"] = 1
            ms = next((_spec(x) for x in d["machinestatus"]), {})
            stage = str(ms.get("stage") or "unknown")
            status = ms.get("status") if isinstance(ms.get("status"), dict) else {}
            ready = bool(status.get("ready", False))
            unmet = [str(c.get("name")) for c in status.get("unmetConditions") or [] if isinstance(c, dict)]
            facts[f"node/{n}/stage"] = stage
            facts[f"node/{n}/ready"] = int(ready)
            facts[f"node/{n}/version"] = info.get("version", "")
            facts[f"node/{n}/role"] = info.get("role", "")
            bad_services = 0
            for svc in d["services"]:
                s = _spec(svc)
                running, healthy = bool(s.get("running")), s.get("healthy")
                if s.get("unknown"):
                    healthy = True
                finished = str(s.get("state", "")).lower() in ("finished", "skipped")
                if (not running and not finished) or (running and healthy is False):
                    bad_services += 1
                    items.append(Item(f"service/{n}/{_id(svc)}", f"{n} {_id(svc)}", Severity.parse(sev["service"]),
                                      "not running" if not running else "unhealthy", labels={**labels, "kind": "service"}))
            facts[f"node/{n}/services_bad"] = bad_services
            if stage != "running":
                items.append(Item(f"node/{n}", n, Severity.parse(sev["stage"]), f"stage {stage}", labels=labels))
            elif not ready:
                items.append(Item(f"node/{n}", n, Severity.parse(sev["not_ready"]),
                                  "not ready: " + (", ".join(unmet)[:60] or "unmet conditions"), labels=labels))
            else:
                items.append(Item(f"node/{n}", n, Severity.OK, f"running {info.get('version', '')}".strip(), labels=labels))
            for vol in d["volumestatus"]:
                s = _spec(vol)
                phase = str(s.get("phase") or "").lower()
                vid = _id(vol)
                size, used = s.get("size"), s.get("used")
                if phase in ("failed", "missing"):
                    items.append(Item(f"volume/{n}/{vid}", f"{n} {vid}", Severity.parse(sev["volume"]), f"volume {phase}",
                                      labels={**labels, "kind": "volume"}))
                elif isinstance(size, (int, float)) and isinstance(used, (int, float)) and size > 0:
                    pct = 100.0 * used / size
                    facts[f"node/{n}/vol/{vid}"] = round(pct, 1)
                    if pct >= vol_warn:
                        items.append(Item(f"volume/{n}/{vid}", f"{n} {vid}", Severity.parse(sev["volume"]),
                                          f"{pct:.0f}% used", labels={**labels, "kind": "volume"}))
            if len(versions) > 0 and info.get("version"):
                top = versions.most_common()
                tie = len(top) > 1 and top[0][1] == top[1][1]
                if info["version"] != top[0][0] or (tie and len(top) > 1):
                    others = "/".join(sorted(v for v in versions if v != info["version"]))
                    items.append(Item(f"version/{n}", f"{n} version", Severity.parse(sev["drift"]),
                                      f"Talos {info['version']}, others {others}", labels={**labels, "kind": "version"}))
            if top_ext and n in self._ext and tuple(self._ext[n]) != top_ext[0] and len(ext_sets) > 1:
                items.append(Item(f"extensions/{n}", f"{n} extensions", Severity.parse(sev["drift"]),
                                  "extensions or installer image differ from the other nodes", labels={**labels, "kind": "version"}))
        # etcd: every configured node that runs etcd must have a local etcd member id
        if etcd:
            members_ok = 0
            for n, docs in etcd.items():
                if docs is None:
                    continue
                host = roster.get(n, {}).get("hostname") or n
                if any(str(_spec(e).get("memberID") or "") for e in docs):
                    members_ok += 1
                else:
                    items.append(Item(f"etcd/{host}", f"etcd {host}", Severity.parse(sev["etcd_member"]),
                                      "control plane node is not an etcd member", labels={"host": n, "kind": "etcd"}))
            facts["etcd/members"] = members_ok
        vip = str(cfg.get("vip") or "")
        if vip:
            answered = [n for n in nodes if "error" not in data[n]]
            held = [n for n in answered if any(str(_spec(a).get("address") or "").split("/")[0] == vip
                                               for a in data[n].get("addressstatus", []))]
            facts["vip/holder"] = held[0] if held else ""
            if not held:
                lost = len(answered) < len(nodes)
                items.append(Item("vip/api", f"VIP {vip}", Severity.UNKNOWN if lost else Severity.parse(sev["vip"]),
                                  "held by nobody that answered" if lost else "held by no node",
                                  labels={"kind": "vip"}))
            else:
                items.append(Item("vip/api", f"VIP {vip}", Severity.OK, f"held by {held[0]}", labels={"kind": "vip"}))
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        if ctx.config.get("summary_path"):
            nodes, data, _m, _e = self._read_summary(ctx)
            ok = sum(1 for n in nodes if "error" not in data.get(n, {"error": 1}))
            return f"summary read; {ok} of {len(nodes)} nodes answered"
        node = self._nodes(ctx)[0]
        ms = await self._run(ctx, node, "machinestatus")
        stage = next((_spec(x).get("stage") for x in ms), "?")
        return f"connected; {node} stage {stage}"


# ---- widgets -------------------------------------------------------------------------------------------------------


class NodesWidget:
    """One row per node: stage, ready, unhealthy services, Talos version. Options: ``max``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        names = sorted({k.split("/")[1] for k in view.facts if k.startswith("node/") and k.endswith("/reachable")})
        if self.max:
            names = names[: self.max]
        if not names:
            notice(canvas, view, "no nodes" if "nodes" in view.facts else "no data")
            return
        rows = []
        for n in names:
            f = view.facts
            if not f[f"node/{n}/reachable"]:
                rows.append((Cell(n, C_WHITE), Cell("UNREACHABLE", C_RED, True), "-", "-", "-"))
                continue
            stage, ready, bad = f[f"node/{n}/stage"], f[f"node/{n}/ready"], f[f"node/{n}/services_bad"]
            ok = stage == "running" and ready and not bad
            rows.append((Cell(n, C_WHITE), Cell(stage if ready or stage != "running" else "not ready", C_GREEN if ok else C_YELLOW, not ok),
                         {"controlplane": "cp"}.get(str(f[f"node/{n}/role"]), str(f[f"node/{n}/role"]) or "-"), Cell(str(bad) if bad else "0", C_RED if bad else C_GREY, bool(bad)),
                         str(f[f"node/{n}/version"] or "-")))
        draw_table(canvas, (Column("NODE", 6, 10, max_width=24), Column("STAGE", 7, 9), Column("ROLE", 4, 4, max_width=14),
                            Column("BAD", 3, 6, "r"), Column("VERSION", 7, 3)), rows)


class SummaryWidget:
    """Nodes answering, etcd members, the VIP holder, problems."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "nodes" not in f:
            notice(canvas, view, "no data")
            return
        lines: list[tuple[str, str, int]] = [
            ("nodes", f"{f['nodes_reachable']}/{f['nodes']} answering", C_GREEN if f["nodes_reachable"] == f["nodes"] else C_RED)]
        if "etcd/members" in f:
            lines.append(("etcd", f"{f['etcd/members']} members", C_GREY))
        if "vip/holder" in f:
            lines.append(("vip", f"held by {f['vip/holder']}" if f["vip/holder"] else "held by nobody",
                          C_GREEN if f["vip/holder"] else C_RED))
        crit = any(i.severity is Severity.CRIT for i in view.problems)
        lines.append(("problems", str(len(view.problems)) if view.problems else "none",
                      C_RED if crit else C_YELLOW if view.problems else C_GREEN))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))


TalosPlugin.widgets = {"nodes": NodesWidget, "summary": SummaryWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
NodesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
