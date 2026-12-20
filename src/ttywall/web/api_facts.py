"""``GET /api/v1/facts``: the facts the configured sources publish now, for the fact picker in source forms (#408).

Read-only view of the store: per source its id, type and the keys of its single-value facts (text, number, true/false)
with a short text of the value (bounded); lists and mappings are left out (a reference needs one value, and their text
could be large). Nothing is stored; a source not yet collected lists no facts."""
from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from ttywall.config import plugins_with_builtin
from ttywall.web.auth import ApiError, require
from ttywall.web.context import CTX, redact_urls, visible

MAX_KEYS = 500      # per source
MAX_KEY = 120       # the longest fact key a reference accepts


def fact_list(ctx) -> list[dict[str, Any]]:
    cfg, store = ctx.config_getter(), ctx.store
    known = set(store.source_ids())
    out: list[dict[str, Any]] = []
    for p in sorted(plugins_with_builtin(cfg), key=lambda x: x.id.lower()):  # #445: the built-in self source too
        if p.id not in known:
            continue
        facts = store.view(p.id).facts
        keys = []
        for k in sorted(facts, key=str):
            v = facts[k]
            k = str(k)
            if len(k) > MAX_KEY or any(c.isspace() for c in k) or not isinstance(v, (str, int, float, bool)):
                continue
            keys.append({"key": k, "value": visible(str(v)[:200])[:60]})
            if len(keys) >= MAX_KEYS:
                break
        out.append({"source": p.id, "type": p.type, "facts": keys})
    return out


@require("read")
async def facts(request: web.Request) -> web.Response:
    return web.json_response({"sources": fact_list(request.app[CTX])})


MAX_ITEMS = 500
MAX_FACTS = 500
MAX_VALUE = 300
SPARK_POINTS = 60


def _text(v: Any, n: int = MAX_VALUE) -> str:
    if isinstance(v, str):
        t = v
    else:
        try:
            t = json.dumps(v, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            t = str(v)
    return visible(t[:n])


def _spark(points: tuple, n: int = SPARK_POINTS) -> list[float]:
    """The values of a series, thinned to at most ``n`` (the newest always kept)."""
    vals = [float(p[1]) for p in points]
    if len(vals) > n:
        step = (len(vals) - 1) / (n - 1)
        vals = [vals[round(i * step)] for i in range(n)]
    return vals


def source_data(ctx, sid: str) -> dict[str, Any] | None:
    """What one source publishes now (items, facts, series; text sanitised, bounded) next to its state; None when it
    is unknown to the store. Read-only; no options, no secrets."""
    cfg, store = ctx.config_getter(), ctx.store
    if sid not in set(store.source_ids()):
        return None
    v = store.view(sid)
    typ = next((p.type for p in plugins_with_builtin(cfg) if p.id == sid), None)
    acked = {p.item_key for p in store.problems() if p.source_id == sid and p.acked and not p.synthetic}
    items = [{"key": visible(str(i.key))[:200], "severity": i.severity.label, "title": visible(str(i.title))[:300],
              "detail": visible(str(i.detail))[:MAX_VALUE], "since": i.since,
              "acked": bool(i.upstream_ack or i.key in acked)} for i in v.items[:MAX_ITEMS]]
    facts = [{"key": visible(str(k))[:200], "value": _text(v.facts[k])}
             for k in sorted(v.facts, key=str)[:MAX_FACTS]]
    series = []
    for name in sorted(v.series, key=str):
        s = v.series[name]
        pts = _spark(s.points)
        series.append({"name": visible(str(name))[:120], "unit": visible(str(s.unit))[:16], "count": len(s.points),
                       "latest": pts[-1] if pts else None, "points": pts})
    return {
        "id": sid, "type": typ, "state": v.status.state.value, "last_ok": v.status.last_ok, "age": v.age,
        "last_error": visible(redact_urls(v.status.last_error))[:500] if v.status.last_error else None,
        "interval": v.status.interval, "since": v.status.since, "now": v.now, "muted_until": store.muted_until,
        "items": items, "items_total": len(v.items), "facts": facts, "facts_total": len(v.facts), "series": series,
    }


def _pages_using(ctx, sid: str) -> list[str]:
    from ttywall.settings.refs import source_refs
    return sorted({r["id"] for r in source_refs(ctx.settings, sid) if r.get("kind") == "page"}, key=str.lower)


@require("read")
async def plugin_data(request: web.Request) -> web.Response:
    ctx, sid = request.app[CTX], request.match_info["id"]
    doc = source_data(ctx, sid)
    if doc is None:
        raise ApiError(404, "not_found", "no such source")
    doc["pages"] = _pages_using(ctx, sid)
    return web.json_response(doc)


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/facts", facts)
    app.router.add_get(prefix + "/plugins/{id}/data", plugin_data)
