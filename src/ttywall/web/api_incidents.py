"""``GET /api/v1/incidents``: the incident history (core/timeline.py, #133) for the History page of incidents
(#543). Read-only; per source its segments and uptime, and the incidents of single objects (items) as a flat list,
newest first. Bounded: at most ``MAX_HOURS`` back, the history's own limits per source, ``limit`` object incidents."""
from __future__ import annotations

from typing import Any

from aiohttp import web

from ttywall.core import timeline as TL
from ttywall.web.auth import ApiError, require
from ttywall.web.context import CTX, visible

MAX_HOURS = 31 * 24
DEFAULT_LIMIT, MAX_LIMIT = 200, 2000
LEVEL_NAMES = {TL.WARN: "warn", TL.CRIT: "crit", TL.STALE: "unknown"}


def _int(value: str | None, default: int, top: int, name: str) -> int:
    if value is None or value == "":
        return default
    if not (value.isascii() and value.isdigit() and len(value) <= 6 and 1 <= int(value) <= top):
        raise ApiError(400, "invalid", f"{name}: a whole number from 1 to {top}")
    return int(value)


def history(ctx, query) -> dict[str, Any]:
    """The answer of the API and the data of the page; ``query`` has ``hours``, ``source`` and ``limit``."""
    store = ctx.store
    hours = _int(query.get("hours"), 24, MAX_HOURS, "hours")
    limit = _int(query.get("limit"), DEFAULT_LIMIT, MAX_LIMIT, "limit")
    only = query.get("source") or None
    known = store.source_ids()
    if only is not None and only not in known:
        raise ApiError(404, "not_found", "no such source")
    now = store.clock()
    start = now - hours * 3600.0
    tl, ot = store.timeline, store.object_timeline
    sources, incidents = [], []
    for sid in known:
        first = tl.first_seen(sid)
        if first is None or (only is not None and sid != only):
            continue
        sources.append({
            "source": sid, "first": first, "uptime": tl.uptime(sid, hours * 3600.0, now),
            **{k: tl.uptime(sid, w, now) for k, w in TL.WINDOWS.items()},
            "segments": [{"from": a, "to": b, "level": LEVEL_NAMES[lv]} for a, b, lv in tl.spans(sid, start, now)]})
        titles = {i.key: i.title for i in store.view(sid).items}
        for key in TL.objects_of(ot, sid):
            for a, b, lv in ot.spans(TL.object_key(sid, key), start, now):
                incidents.append({"source": sid, "key": visible(key)[:200], "title": visible(str(titles.get(key) or key))[:300],
                                  "level": LEVEL_NAMES[lv], "from": a, "to": b})
    incidents.sort(key=lambda r: (-r["from"], r["source"], r["key"]))
    return {"from": start, "to": now, "hours": hours, "sources": sources, "incidents": incidents[:limit],
            "incidents_total": len(incidents),
            "annotations": [{"at": t, "kind": k, "source": s} for t, k, s in store.annotations.between(start, now)
                            if only is None or s in ("", only)]}


@require("read")
async def incidents(request: web.Request) -> web.Response:
    return web.json_response(history(request.app[CTX], request.query))


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/incidents", incidents)
