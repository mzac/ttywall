"""portainer plugin: environments and containers through the Portainer API (docs/plugins/portainer.md).

Read-only: only ``GET /api/endpoints`` and ``GET /api/endpoints/<id>/docker/containers/json?all=1``, with an access
token (``X-API-Key``) of a read-only user. Nothing is created, started, stopped or restarted. Names and states are
untrusted text: printable characters only, shortened.
"""

from __future__ import annotations

import fnmatch
import json
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView
from ttywall.plugin_api import SizeHints, TermProfile
from ttywall.plugins._common import (C_CYAN, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, notice, read_capped)

MAX_BODY = 16 * 1024 * 1024
MAX_ENDPOINTS = 50
MAX_CONTAINERS = 300
DOCKER_TYPES = (1, 2, 4, 7)  # local Docker, agent, edge agent, edge agent async; Azure/Kubernetes are not read
EXIT_RE = re.compile(r"Exited \((-?\d+)\)")


def clean(v: Any, limit: int = 64) -> str:
    return "".join(c for c in str(v if v is not None else "") if c.isprintable())[:limit]


class PortainerPlugin(Plugin):
    api = 1
    name = "portainer"
    title = "Portainer"
    category = "containers"
    summary = "Environments up/down and unhealthy, exited and restarting containers through Portainer."
    keywords = ("container", "docker", "portainer", "restart", "health")
    default_interval = 60.0
    secrets = {"api_key": "Access token of a Portainer user with read-only access to the environments (X-API-Key)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Portainer URL",
                    "description": "Base URL, for example https://portainer.example.net:9443",
                    "x-ttywall": {"order": 1}},
            "environments": {"type": "array", "items": {"type": "string"}, "maxItems": 50, "title": "Environments",
                             "description": "One per line: environment names (* and ? work) to read. Empty: all Docker environments",
                             "x-ttywall": {"order": 2}},
            "ignore": {"type": "array", "items": {"type": "string"}, "maxItems": 100, "title": "Ignore containers",
                       "description": "One per line: container name patterns (* and ? work) that never raise a problem",
                       "x-ttywall": {"order": 3}},
            "exited": {"type": "string", "enum": ["warn", "info", "ignore"], "default": "warn",
                       "title": "Exited with an error",
                       "description": "Severity of a container that exited with a non-zero code (a clean exit is never a problem)",
                       "x-ttywall": {"order": 4}},
        },
    }

    async def _get(self, ctx: Context, path: str, what: str) -> Any:
        key = ctx.secret("api_key", required=True)
        url = str(ctx.config["url"]).rstrip("/") + path
        async with ctx.http().get(url, headers={"Accept": "application/json", "X-API-Key": key or ""},
                                  allow_redirects=False) as r:
            status = r.status
            raw = await read_capped(r, MAX_BODY, f"the Portainer {what}") if status == 200 else b""
        if status in (401, 403):
            raise AuthError(f"Portainer refused the {what} (HTTP {status}): check the access token")
        if status != 200:
            raise ConnectionError(f"Portainer answered HTTP {status} for the {what}")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"Portainer answered non-JSON for the {what}") from None

    async def _environments(self, ctx: Context) -> list[dict[str, Any]]:
        lst = await self._get(ctx, "/api/endpoints", "environment list")
        if not isinstance(lst, list):
            raise ValueError("unexpected answer from Portainer")
        pats = [str(p) for p in (ctx.config.get("environments") or []) if str(p).strip()]
        out = []
        for e in lst:
            if not isinstance(e, dict) or not isinstance(e.get("Id"), int) or isinstance(e.get("Id"), bool):
                continue
            if e.get("Type") not in DOCKER_TYPES:
                continue
            if pats and not any(fnmatch.fnmatchcase(clean(e.get("Name"), 48), p) for p in pats):
                continue
            out.append(e)
        return out[:MAX_ENDPOINTS]

    @staticmethod
    def _classify(c: Mapping[str, Any], exited: str) -> tuple[Severity, str, str]:
        state = clean(c.get("State"), 16).lower() or "?"
        status = clean(c.get("Status"), 60)
        low = status.lower()
        if state == "restarting":
            return Severity.CRIT, f"restarting loop ({status})", state
        if state == "dead":
            return Severity.CRIT, "dead", state
        if state == "paused":
            return Severity.WARN, "paused", state
        if state == "running":
            if "(unhealthy)" in low:
                return Severity.WARN, f"unhealthy ({status})", state
            return Severity.OK, status or "running", state
        if state == "exited":
            m = EXIT_RE.search(status)
            code = int(m.group(1)) if m else 0
            if code != 0 and exited != "ignore":
                return (Severity.WARN if exited == "warn" else Severity.INFO), f"exited with code {code}", state
            return Severity.OK, status or "exited", state
        return Severity.OK, status or state, state

    async def poll(self, ctx: Context) -> Snapshot:
        envs = await self._environments(ctx)
        exited = str(ctx.config.get("exited") or "warn")
        patterns = [str(p) for p in (ctx.config.get("ignore") or []) if str(p).strip()]
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        counts = {"environments": 0, "down": 0, "running": 0, "unhealthy": 0, "restarting": 0, "stopped": 0}
        for e in envs:
            eid, ename = e["Id"], clean(e.get("Name"), 48) or f"environment {e['Id']}"
            counts["environments"] += 1
            if e.get("Status") != 1:
                counts["down"] += 1
                items.append(Item(f"environment/{eid}", ename, Severity.CRIT, "environment is down",
                                  labels={"kind": "environment"}))
                continue
            items.append(Item(f"environment/{eid}", ename, Severity.OK, "up", labels={"kind": "environment"}))
            try:
                lst = await self._get(ctx, f"/api/endpoints/{eid}/docker/containers/json?all=1", "container list")
            except AuthError:
                items[-1] = Item(f"environment/{eid}", ename, Severity.WARN, "containers not readable (no access)",
                                 labels={"kind": "environment"})
                continue
            except (ConnectionError, ValueError) as ex:
                items[-1] = Item(f"environment/{eid}", ename, Severity.WARN, f"containers not readable: {clean(ex, 80)}",
                                 labels={"kind": "environment"})
                continue
            if not isinstance(lst, list):
                raise ValueError("unexpected answer from Portainer")
            for c in [x for x in lst if isinstance(x, dict)][:MAX_CONTAINERS]:
                names = c.get("Names")
                raw = names[0] if isinstance(names, list) and names else str(c.get("Id") or "?")[:12]
                name = clean(str(raw).lstrip("/"), 48) or "?"
                sev, text, state = self._classify(c, exited)
                if sev >= Severity.INFO and any(fnmatch.fnmatchcase(name, p) for p in patterns):
                    sev = Severity.OK
                if state == "running":
                    counts["running"] += 1
                    counts["unhealthy"] += "(unhealthy)" in text
                elif state == "restarting":
                    counts["restarting"] += 1
                else:
                    counts["stopped"] += 1
                rows.append({"env": ename, "name": name, "state": state, "status": clean(c.get("Status"), 40),
                             "image": clean(c.get("Image"), 60), "sev": int(sev)})
                items.append(Item(f"container/{eid}/{name}", name, sev, text,
                                  labels={"kind": "container", "state": state, "environment": ename}))
        rows.sort(key=lambda r: (-r["sev"], r["env"], r["name"]))
        facts = {"kind": "portainer", **counts, "containers": rows[:MAX_CONTAINERS]}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        envs = await self._environments(ctx)
        return f"connected; {len(envs)} Docker environments"


SEV_FG = {int(Severity.OK): C_GREEN, int(Severity.INFO): C_CYAN, int(Severity.WARN): C_YELLOW, int(Severity.CRIT): C_RED}


class SummaryWidget:
    """KPI blocks: running, unhealthy, restarting, stopped; below them the environments line."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "running" not in f:
            notice(canvas, view, "no data")
            return
        tiles = [Tile("running", str(f["running"]), C_GREEN, "containers"),
                 Tile("unhealthy", str(f["unhealthy"]), C_YELLOW if f["unhealthy"] else C_WHITE, "health check"),
                 Tile("restarting", str(f["restarting"]), C_RED if f["restarting"] else C_WHITE, "loop"),
                 Tile("stopped", str(f["stopped"]), C_WHITE, "not running")]
        tile_w = 14 if canvas.w < 60 else 18
        draw_tiles(canvas, tiles, tile_w)
        y = 3 * -(-len(tiles) // max(1, canvas.w // tile_w))
        if y < canvas.h:
            canvas.text_ellipsis(0, y, f"{f['environments']} environments, {f['down']} down", canvas.w,
                                 C_RED if f["down"] else C_GREY)


class ContainersWidget:
    """Containers, worst first. Options: ``max`` (rows), ``problems_only``."""

    COLUMNS = (Column("STATE", 5, 10), Column("NAME", 8, 9, max_width=40), Column("ENV", 4, 3, max_width=24),
               Column("STATUS", 8, 4, max_width=32), Column("IMAGE", 8, 1, max_width=48))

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
            (Cell(r["state"], SEV_FG.get(r["sev"], C_GREY), True), Cell(r["name"], C_WHITE), Cell(r["env"], C_GREY),
             r["status"], Cell(r["image"], C_GREY)) for r in rows])


SummaryWidget.size_hints = SizeHints((28, 6), (50, 8), (100, 16), "both")
ContainersWidget.size_hints = SizeHints((32, 6), (100, 20), None, "both")
PortainerPlugin.widgets = {"summary": SummaryWidget, "containers": ContainersWidget, "problems": ProblemsWidget}
