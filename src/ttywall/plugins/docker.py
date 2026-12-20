"""docker plugin: containers and host of a Docker Engine behind a read-only socket proxy (docs/plugins/docker.md).

Read-only: only ``GET /info``, ``GET /containers/json?all=1`` and ``GET /containers/<id>/json`` (inspect, for the restart
policy and the restart count). Nothing is created, started, stopped, restarted or executed, and the endpoint is never the
raw Docker socket: it is a socket proxy that allows GET on those paths only (or a TCP endpoint with TLS client
certificates). Container names, images and states are untrusted text: printable characters only, shortened.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView
from ttywall.plugin_api import SizeHints, TermProfile
from ttywall.plugins._common import (C_CYAN, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, notice, parse_iso, read_capped)

MAX_BODY = 16 * 1024 * 1024
MAX_CONTAINERS = 300
MAX_INSPECT = 200
INSPECT_PARALLEL = 4
NEVER_RESTARTS = ("", "no")


def clean(v: Any, limit: int = 64) -> str:
    return "".join(c for c in str(v if v is not None else "") if c.isprintable())[:limit]


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _epoch(text: Any) -> float | None:
    dt = parse_iso(text)
    try:
        t = dt.timestamp() if dt else None
    except (OverflowError, OSError, ValueError):
        return None
    return t if t and t > 86400 else None  # Docker writes year 1 for "never"


class DockerPlugin(Plugin):
    api = 1
    name = "docker"
    title = "Docker"
    category = "containers"
    summary = "Unhealthy, restarting and stopped containers and host info of a Docker Engine."
    keywords = ("container", "docker", "compose", "restart", "health", "socket proxy")
    default_interval = 30.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Endpoint",
                    "description": "Base URL of a read-only Docker socket proxy (http://docker-proxy.example.net:2375) "
                                   "or of an engine's TCP endpoint with TLS (https://node1.example.net:2376). Never the raw socket",
                    "x-ttywall": {"order": 1}},
            "client_cert": {"type": "string", "title": "Client certificate file",
                            "description": "PEM file of the TLS client certificate (with the CA file option for the engine's CA)",
                            "x-ttywall": {"order": 2, "advanced": True}},
            "client_key": {"type": "string", "title": "Client key file",
                           "description": "PEM file of the client certificate's private key (a path on the server, not the key itself)",
                           "x-ttywall": {"order": 3, "advanced": True}},
            "ignore": {"type": "array", "items": {"type": "string"}, "maxItems": 100, "title": "Ignore containers",
                       "description": "One per line: container name patterns (* and ? work) that never raise a problem",
                       "x-ttywall": {"order": 4}},
            "restart_warn": {"type": "integer", "minimum": 0, "maximum": 1000, "default": 3, "title": "Warn at restarts",
                             "description": "Warning when a running container has restarted this many times and started within "
                                            "the restart window. 0: never",
                             "x-ttywall": {"order": 5}},
            "restart_window": {"type": "integer", "minimum": 60, "maximum": 2592000, "default": 3600,
                               "title": "Restart window", "description": "A restart count only counts while the container started "
                               "less than this long ago",
                               "x-ttywall": {"order": 6, "unit": "s"}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    # -- requests --
    async def _get(self, ctx: Context, path: str, what: str, missing_ok: bool = False) -> Any:
        opts = {k: ctx.config[k] for k in ("client_cert", "client_key") if ctx.config.get(k)}
        url = str(ctx.config["url"]).rstrip("/") + path
        async with ctx.http(**opts).get(url, headers={"Accept": "application/json"}) as r:
            status = r.status
            raw = await read_capped(r, MAX_BODY, f"the Docker {what}") if status == 200 else b""
        if status == 404 and missing_ok:
            return None
        if status in (401, 403):
            raise AuthError(f"the Docker endpoint refused the {what} (HTTP {status}): the socket proxy needs "
                            "CONTAINERS=1 and INFO=1")
        if status != 200:
            raise ConnectionError(f"Docker answered HTTP {status} for the {what}")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"Docker answered non-JSON for the {what}") from None

    async def _inspect_all(self, ctx: Context, containers: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
        out: dict[str, Mapping[str, Any]] = {}
        sem = asyncio.Semaphore(INSPECT_PARALLEL)

        async def one(c: Mapping[str, Any]) -> None:
            cid = str(c.get("Id") or "")
            if not cid or not all(ch in "0123456789abcdefABCDEF" for ch in cid):
                return
            async with sem:
                # a container removed between the list and its inspect answers 404: skip it, not the whole poll
                doc = await self._get(ctx, f"/containers/{cid}/json", "container details", missing_ok=True)
            if isinstance(doc, dict):
                out[cid] = doc

        await asyncio.gather(*(one(c) for c in containers[:MAX_INSPECT]))
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        now = self._now()
        info = await self._get(ctx, "/info", "host info")
        lst = await self._get(ctx, "/containers/json?all=1", "container list")
        if not isinstance(info, dict) or not isinstance(lst, list):
            raise ValueError("unexpected answer from Docker")
        containers = [c for c in lst if isinstance(c, dict)][:MAX_CONTAINERS]
        details = await self._inspect_all(ctx, containers)
        try:
            return self._build(ctx, now, info, containers, details)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Docker ({type(e).__name__})") from None

    # -- model --
    @staticmethod
    def _classify(c: Mapping[str, Any], d: Mapping[str, Any], now: float, warn_at: int, window: int
                  ) -> tuple[Severity, str, dict[str, Any]]:
        st = d.get("State") if isinstance(d.get("State"), dict) else {}
        state = clean(c.get("State") or st.get("Status") or "?", 16).lower()
        hc = st.get("Health") if isinstance(st.get("Health"), dict) else {}
        health = clean(hc.get("Status"), 16).lower()
        hostcfg = d.get("HostConfig") if isinstance(d.get("HostConfig"), dict) else {}
        policy = hostcfg.get("RestartPolicy") if isinstance(hostcfg.get("RestartPolicy"), dict) else {}
        pol = clean(policy.get("Name"), 24).lower()
        restarts = _int(d.get("RestartCount"))
        code = _int(st.get("ExitCode"))
        started = _epoch(st.get("StartedAt"))
        extra = {"state": state, "health": health, "policy": pol or "no", "restarts": restarts, "exit": code,
                 "started": started}
        if state == "restarting" or st.get("Restarting"):
            return Severity.CRIT, f"restarting loop ({restarts} restarts, last exit {code})", extra
        if state == "dead":
            return Severity.CRIT, "dead", extra
        if state in ("exited", "created") and pol not in NEVER_RESTARTS and not (pol == "on-failure" and code == 0):
            if state == "created":
                return Severity.CRIT, f"never started (restart policy {pol})", extra
            return Severity.CRIT, f"exited with code {code} (restart policy {pol})", extra
        if state == "exited" and code != 0:
            return Severity.INFO, f"exited with code {code}", extra
        if state == "paused":
            return Severity.WARN, "paused", extra
        if state == "running":
            if health == "unhealthy":
                return Severity.WARN, "unhealthy", extra
            if warn_at and restarts >= warn_at and started and now - started < window:
                return Severity.WARN, f"{restarts} restarts, up {fmt_age(now - started)}", extra
            up = f"up {fmt_age(now - started)}" if started else "running"
            return Severity.OK, up + (f", {health}" if health in ("healthy", "starting") else ""), extra
        return Severity.OK, state, extra

    def _build(self, ctx: Context, now: float, info: Mapping[str, Any], containers: list[Mapping[str, Any]],
               details: Mapping[str, Mapping[str, Any]]) -> Snapshot:
        patterns = [str(p) for p in (ctx.config.get("ignore") or []) if str(p).strip()]
        warn_at = int(ctx.config.get("restart_warn", 3))
        window = int(ctx.config.get("restart_window", 3600))
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        counts = {"running": 0, "paused": 0, "stopped": 0, "unhealthy": 0, "restarting": 0}
        for c in containers:
            names = c.get("Names")
            raw_name = names[0] if isinstance(names, list) and names else str(c.get("Id") or "?")[:12]
            name = clean(str(raw_name).lstrip("/"), 48) or "?"
            sev, text, extra = self._classify(c, details.get(str(c.get("Id")), {}), now, warn_at, window)
            ignored = any(fnmatch.fnmatchcase(name, p) for p in patterns)
            if ignored and sev >= Severity.INFO:
                sev = Severity.OK
            state = extra["state"]
            counts[{"running": "running", "paused": "paused", "restarting": "restarting"}.get(state, "stopped")] += 1
            counts["unhealthy"] += extra["health"] == "unhealthy"
            rows.append({"name": name, "image": clean(c.get("Image"), 60), "status": clean(c.get("Status"), 40),
                         "sev": int(sev), **extra})
            items.append(Item(f"container/{name}", name, sev, text, labels={"kind": "container", "state": state}))
        rows.sort(key=lambda r: (-r["sev"], r["name"]))
        total = _int(info.get("Containers")) or len(containers)
        host = clean(info.get("Name"), 48)
        version = clean(info.get("ServerVersion"), 24)
        items.insert(0, Item("host", host or "docker host", Severity.OK,
                             f"Docker {version}, {counts['running']} of {len(containers)} running",
                             labels={"kind": "host"}))
        facts: dict[str, Any] = {
            "kind": "docker", "host": host, "version": version, "os": clean(info.get("OperatingSystem"), 48),
            "kernel": clean(info.get("KernelVersion"), 32), "cpus": _int(info.get("NCPU")),
            "memory": _int(info.get("MemTotal")), "images": _int(info.get("Images")),
            "total": total, "listed": len(containers), **counts, "containers": rows[:MAX_CONTAINERS]}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        info = await self._get(ctx, "/info", "host info")
        lst = await self._get(ctx, "/containers/json?all=1", "container list")
        if not isinstance(info, dict) or not isinstance(lst, list):
            raise ValueError("unexpected answer from Docker")
        return f"connected; Docker {clean(info.get('ServerVersion'), 24)}, {len(lst)} containers"


# ---- widgets ---------------------------------------------------------------------------------------------------

SEV_FG = {int(Severity.OK): C_GREEN, int(Severity.INFO): C_CYAN, int(Severity.WARN): C_YELLOW, int(Severity.CRIT): C_RED}


class SummaryWidget:
    """KPI blocks: running, unhealthy, restarting, stopped; below them the host line."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "running" not in f:
            notice(canvas, view, "no data")
            return
        tiles = [Tile("running", str(f["running"]), C_GREEN, f"of {f['listed']}"),
                 Tile("unhealthy", str(f["unhealthy"]), C_YELLOW if f["unhealthy"] else C_WHITE, "health check"),
                 Tile("restarting", str(f["restarting"]), C_RED if f["restarting"] else C_WHITE, "loop"),
                 Tile("stopped", str(f["stopped"]), C_WHITE, "not running")]
        tile_w = 14 if canvas.w < 60 else 18
        draw_tiles(canvas, tiles, tile_w)
        y = 3 * -(-len(tiles) // max(1, canvas.w // tile_w))
        if y < canvas.h:
            gib = f["memory"] / 2**30
            canvas.text_ellipsis(0, y, f"{f['host'] or 'host'}  Docker {f['version']}  {f['cpus']} cpu  {gib:.0f} GiB  "
                                       f"{f['images']} images", canvas.w, C_GREY)


class ContainersWidget:
    """Containers, worst first. Options: ``max`` (rows), ``problems_only`` (true: only containers with a problem)."""

    COLUMNS = (Column("STATE", 5, 10), Column("NAME", 8, 9, max_width=40), Column("STATUS", 8, 4, max_width=32),
               Column("RST", 3, 2, "r"), Column("IMAGE", 8, 1, max_width=48))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.problems_only = bool(o.get("problems_only"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("containers")
        if rows is None:
            notice(canvas, view, "no data")
            return
        if self.problems_only:
            rows = [r for r in rows if r["sev"] >= int(Severity.INFO)]
        if self.max:
            rows = rows[: self.max]
        if not rows:
            notice(canvas, view, "no problem containers" if self.problems_only else "no containers")
            return
        draw_table(canvas, self.COLUMNS, [
            (Cell(r["state"], SEV_FG.get(r["sev"], C_GREY), True), Cell(r["name"], C_WHITE), r["status"],
             str(r["restarts"]), Cell(r["image"], C_GREY)) for r in rows])


SummaryWidget.size_hints = SizeHints((28, 6), (50, 8), (100, 16), "both")
ContainersWidget.size_hints = SizeHints((32, 6), (100, 20), None, "both")
DockerPlugin.widgets = {"summary": SummaryWidget, "containers": ContainersWidget, "problems": ProblemsWidget}
