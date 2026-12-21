"""http_json plugin: GET a JSON document, pick values with JSON pointers, apply severity rules
(docs/plugins/http_json.md). Several endpoints per instance. Read-only: only ``GET``.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import math
import re
from typing import Any, Mapping
from urllib.parse import urljoin, urlsplit

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_num, notice, read_capped, parse_options, threshold_severity)

SEV_CHOICES = ["ok", "info", "warn", "crit"]
NAME_RE = r"^[a-z][a-z0-9_]{0,39}$"
HEADER_RE = r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$"  # an HTTP token (RFC 9110)
MAX_BODY = 2 * 1024 * 1024
FG = {Severity.OK: C_GREEN, Severity.INFO: C_GREY, Severity.WARN: C_YELLOW, Severity.CRIT: C_RED,
      Severity.UNKNOWN: C_GREY}
_MISSING = object()


def resolve_pointer(doc: Any, pointer: str) -> Any:
    """RFC 6901. Returns ``_MISSING`` when the path does not exist."""
    if pointer == "":
        return doc
    if not pointer.startswith("/"):
        raise ValueError("a JSON pointer starts with /")
    cur = doc
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict):
            if part not in cur:
                return _MISSING
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return _MISSING
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def _text(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return f"<{type(v).__name__} of {len(v)}>"
    return str(v)


VALUE_OPTIONS: dict[str, Any] = {
    "title": str, "unit": str, "warn": float, "crit": float, "dir": ("above", "below"), "crit_if": list,
    "warn_if": list, "ok_if": list, "on_missing": tuple(SEV_CHOICES)}


def parse_config(cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``endpoints`` lines ``name url`` and ``values`` lines ``endpoint name pointer [key=value ...]`` ->
    ``[{name, url, values: [..]}]`` in the order given."""
    import shlex

    eps: dict[str, dict[str, Any]] = {}
    for n, line in enumerate(cfg.get("endpoints") or [], 1):
        parts = str(line).split()
        if len(parts) != 2 or not re.match(NAME_RE, parts[0]):
            raise ValueError(f"endpoints line {n}: expected 'name url' (name: lowercase letters, digits, _)")
        if parts[0] in eps:
            raise ValueError(f"endpoints line {n}: name {parts[0]!r} is used twice")
        eps[parts[0]] = {"name": parts[0], "url": parts[1], "values": []}
    for n, line in enumerate(cfg.get("values") or [], 1):
        where = f"values line {n}"
        try:
            parts = shlex.split(str(line))
        except ValueError:
            raise ValueError(f"{where}: unbalanced quotes") from None
        if len(parts) < 3 or not re.match(NAME_RE, parts[1]):
            raise ValueError(f"{where}: expected 'endpoint name pointer [options]'")
        if parts[0] not in eps:
            raise ValueError(f"{where}: no endpoint named {parts[0][:40]!r}")
        o = parse_options(" ".join(shlex.quote(x) for x in parts[3:]), VALUE_OPTIONS, where)
        if any(v["name"] == parts[1] for v in eps[parts[0]]["values"]):
            raise ValueError(f"{where}: value {parts[1]!r} is used twice in {parts[0]!r}")
        eps[parts[0]]["values"].append({"name": parts[1], "pointer": parts[2], "title": o.get("title"),
                                        "unit": o.get("unit"), "warn": o.get("warn"), "crit": o.get("crit"),
                                        "direction": o.get("dir", "above"), "crit_if": o.get("crit_if"),
                                        "warn_if": o.get("warn_if"), "ok_if": o.get("ok_if"),
                                        "on_missing": o.get("on_missing", "warn")})
    if not eps:
        raise ValueError("endpoints: at least one endpoint is needed")
    if not any(e["values"] for e in eps.values()):
        raise ValueError("values: at least one value is needed")
    return [e for e in eps.values() if e["values"]]


def _client_error() -> type[BaseException]:
    try:
        import aiohttp
    except ImportError:  # pragma: no cover
        return OSError
    return aiohttp.ClientError


class HttpJsonPlugin(Plugin):
    api = 1
    name = "http_json"
    title = "HTTP JSON"
    category = "generic"
    summary = "Any JSON HTTP endpoint turned into items and facts."
    keywords = ('rest', 'api', 'json', 'custom')
    default_interval = 60.0
    secrets = {"token": "Token for bearer authentication, or the value of the custom header (optional)",
               "password": "Password for basic authentication, when a username is set (optional)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["endpoints", "values"],
        "properties": {
            "base_url": {"type": "string", "format": "uri", "title": "Base URL",
                         "description": "Optional; endpoint URLs may then be paths (/api/health)",
                         "x-ttywall": {"order": 1}},
            "auth": {"enum": ["none", "bearer", "header", "basic"], "default": "none", "title": "Authentication",
                     "description": "bearer: Authorization: Bearer <token>; header: <header name>: <token>; "
                                    "basic: username and password", "x-ttywall": {"order": 2}},
            "header_name": {"type": "string", "title": "Header name",
                            "description": "For auth 'header' (X-Api-Key); the secret 'token' is its value",
                            "x-ttywall": {"order": 3}},
            "username": {"type": "string", "title": "Username", "description": "For auth 'basic'",
                         "x-ttywall": {"order": 4}},
            "endpoints": {"type": "array", "minItems": 1, "maxItems": 20,
                          "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s+\S+\s*$"},
                          "title": "Endpoints",
                          "description": "One per line: name url. The URL is absolute, or a path under the base URL "
                                         "(health /api/health). Each endpoint is one GET per poll",
                          "x-ttywall": {"order": 5}},
            "values": {"type": "array", "minItems": 1, "maxItems": 200,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s+[a-z][a-z0-9_]{0,39}\s+\S"},
                       "title": "Values",
                       "description": "One per line: endpoint name pointer [options]. The pointer is RFC 6901 (/db/ok, "
                                      "/queues/0/depth). Options: title=\"DB\" unit=ms warn=50 crit=200 dir=above|below "
                                      "crit_if=down,false warn_if=degraded* ok_if=ok,up on_missing=ok|info|warn|crit",
                       "x-ttywall": {"order": 6}},
        },
    }

    def _url(self, ctx: Context, ep: Mapping[str, Any]) -> str:
        url = str(ep["url"])
        base = ctx.config.get("base_url")
        if base and not urlsplit(url).scheme:
            return urljoin(str(base).rstrip("/") + "/", url.lstrip("/"))
        if not urlsplit(url).scheme:
            raise ValueError(f"endpoint {ep['name']!r} needs an absolute URL or a base URL")
        return url

    async def _fetch(self, ctx: Context, ep: Mapping[str, Any]) -> Any:
        mode = ctx.config.get("auth", "none")
        headers = {"Accept": "application/json"}
        auth = None
        if mode == "bearer":
            headers["Authorization"] = f"Bearer {ctx.secret('token', required=True)}"
        elif mode == "header":
            name = str(ctx.config.get("header_name") or "")
            if not re.match(HEADER_RE, name):
                raise ValueError("auth 'header' needs a valid header name")
            headers[name] = ctx.secret("token", required=True) or ""
        elif mode == "basic":
            import aiohttp

            auth = aiohttp.BasicAuth(str(ctx.config.get("username") or ""), ctx.secret("password", required=True) or "")
        # with credentials, redirects are not followed: a custom header would travel to wherever it points
        async with ctx.http().get(self._url(ctx, ep), headers=headers, auth=auth,
                                  allow_redirects=mode == "none") as r:
            if r.status in (401, 403):
                raise AuthError(f"{ep['name']}: the endpoint rejected the credentials (HTTP {r.status})")
            if 300 <= r.status < 400:
                raise ConnectionError(f"{ep['name']}: the endpoint redirects (HTTP {r.status}); with "
                                      "authentication give the final URL")
            if r.status != 200:
                raise ConnectionError(f"{ep['name']}: the endpoint answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, f"{ep['name']}: the answer")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"{ep['name']}: the endpoint answered non-JSON") from None

    async def poll(self, ctx: Context) -> Snapshot:
        items: list[Item] = []
        facts: dict[str, Any] = {}
        endpoints = parse_config(ctx.config)
        for ep in endpoints:
            self._url(ctx, ep)  # a configuration error fails the source before any request
        first_error: Exception | None = None
        failed = 0
        for ep in endpoints:
            try:
                doc = await self._fetch(ctx, ep)
            except AuthError:
                raise
            except (ConnectionError, ValueError, OSError, asyncio.TimeoutError, _client_error()) as e:
                # one endpoint down: its values are unknown (a problem), the others still count;
                # every endpoint down fails the source (back-off, old data stays with its age)
                first_error = first_error or e
                failed += 1
                why = (str(e) or type(e).__name__).removeprefix(f"{ep['name']}: ")
                for v in ep["values"]:
                    items.append(Item(f"{ep['name']}/{v['name']}", str(v.get("title") or v["name"]), Severity.UNKNOWN,
                                      why[:60], labels={"kind": "value", "endpoint": str(ep["name"]),
                                                        "unit": str(v.get("unit") or ""), "error": "1"}))
                continue
            for v in ep["values"]:
                items.append(self._item(ep, v, doc, facts))
        if failed == len(endpoints) and first_error is not None:
            raise first_error
        facts["endpoints"] = len(endpoints)
        facts["endpoints_failed"] = failed
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _item(ep: Mapping[str, Any], v: Mapping[str, Any], doc: Any, facts: dict[str, Any]) -> Item:
        title = str(v.get("title") or v["name"])
        key = f"{ep['name']}/{v['name']}"
        labels = {"kind": "value", "endpoint": str(ep["name"]), "unit": str(v.get("unit") or "")}
        try:
            got = resolve_pointer(doc, str(v["pointer"]))
        except ValueError as e:
            return Item(key, title, Severity.parse(v.get("on_missing", "warn")), str(e)[:60], labels=labels)
        if got is _MISSING or got is None:
            return Item(key, title, Severity.parse(v.get("on_missing", "warn")), "not in the answer", labels=labels)
        num = float(got) if isinstance(got, (int, float)) and not isinstance(got, bool) else None
        text = _text(got)
        has_limits = v.get("warn") is not None or v.get("crit") is not None
        if num is None and has_limits and isinstance(got, str):
            try:  # many services send numbers as strings ("42.5")
                num = float(got.strip())
            except ValueError:
                num = None
        if num is not None and not math.isfinite(num):
            num = None
        low = text.lower()
        sev = Severity.OK
        if has_limits:
            sev = (threshold_severity(num, v.get("warn"), v.get("crit"), v.get("direction", "above"))
                   if num is not None else Severity.UNKNOWN)  # thresholds on a value that is not a number
        if any(fnmatch.fnmatchcase(low, str(p).lower()) for p in v.get("crit_if") or []):
            sev = max(sev, Severity.CRIT)
        elif any(fnmatch.fnmatchcase(low, str(p).lower()) for p in v.get("warn_if") or []):
            sev = max(sev, Severity.WARN)
        elif v.get("ok_if") and not any(fnmatch.fnmatchcase(low, str(p).lower()) for p in v["ok_if"]):
            sev = max(sev, Severity.WARN)
        shown = fmt_num(num, str(v.get("unit") or "")) if num is not None else text[:60]
        fact = f"{ep['name']}_{v['name']}"
        facts[fact] = num if num is not None else text[:60]
        return Item(key, title, sev, shown, labels={**labels, "value": text[:60]})

    async def test(self, ctx: Context) -> str:
        n = 0
        for ep in parse_config(ctx.config):
            await self._fetch(ctx, ep)
            n += 1
        return f"connected; {n} endpoint{'s' if n != 1 else ''} answered JSON"


# ---- widgets -------------------------------------------------------------------------------------------------------


def _values(view: SourceView, endpoint: str | None = None) -> list[Item]:
    return [i for i in view.items if i.labels.get("kind") == "value"
            and (not endpoint or i.labels.get("endpoint") == endpoint)]


def _fg(i: Item) -> int:
    return FG.get(i.severity, C_GREY)


class TableWidget:
    """Name, value and state of every value. Options: ``endpoint`` (one endpoint), ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.endpoint = str(o["endpoint"]) if o.get("endpoint") else None
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = _values(view, self.endpoint)
        if not items:
            notice(canvas, view, "no data")
            return
        if self.max:
            items = items[: self.max]
        rows = []
        for i in items:
            word = {Severity.CRIT: "CRIT", Severity.WARN: "WARN"}.get(i.severity, "")
            rows.append((Cell(i.title, C_WHITE), Cell(i.detail, _fg(i), i.severity >= Severity.WARN), Cell(word, _fg(i), True)))
        draw_table(canvas, (Column("NAME", 8, 9), Column("VALUE", 6, 10, "r"), Column("STATE", 4, 4)), rows)

    def preferred_size(self, view: SourceView, cols: int) -> tuple[int, int]:
        """Issue #280: a header line and one line per value; the longest name and value wide."""
        items = _values(view, self.endpoint)
        items = items[: self.max] if self.max else items
        if not items:
            return 24, 4
        w = max(len(i.title) for i in items) + max(len(i.detail) for i in items) + 14
        return min(max(w, 32), max(cols, 32)), len(items) + 3


class TilesWidget:
    """KPI blocks, one per value. Options: ``endpoint``, ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.endpoint = str(o["endpoint"]) if o.get("endpoint") else None
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = _values(view, self.endpoint)
        if not items:
            notice(canvas, view, "no data")
            return
        if self.max:
            items = items[: self.max]
        draw_tiles(canvas, [Tile(i.title, i.detail, _fg(i), i.labels.get("endpoint", "")) for i in items])


class KpiWidget:
    """One value, large. Options: ``value`` (``endpoint/name``, default the first)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.value = str(o["value"]) if o.get("value") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = _values(view)
        if self.value:
            items = [i for i in items if i.key == self.value]
        if not items:
            notice(canvas, view, "no data")
            return
        i = items[0]
        canvas.text_ellipsis(0, 0, i.title, canvas.w, C_DIM)
        if canvas.h > 1:
            canvas.text_ellipsis(0, 1, i.detail, canvas.w, _fg(i), bold=True)
        if canvas.h > 2:
            canvas.text_ellipsis(0, 2, i.labels.get("endpoint", ""), canvas.w, C_DIM)


HttpJsonPlugin.widgets = {"table": TableWidget, "tiles": TilesWidget, "kpi": KpiWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
TableWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
TilesWidget.size_hints = SizeHints((24, 6), (60, 12), None, "both")
KpiWidget.size_hints = SizeHints((16, 3), (30, 6), (80, 12), "both")
