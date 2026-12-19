"""``GET /api/v1/facts``: the facts the configured sources publish now, for the fact picker in source forms (#408).

Read-only view of what ``/api/state`` already shows: per source its id, type and fact keys with a short text of the
value (bounded). Nothing is stored; sources not yet collected answer an empty list."""
from __future__ import annotations

from typing import Any

from aiohttp import web

from ttywall.web.auth import require
from ttywall.web.context import CTX, visible

MAX_KEYS = 500      # per source
MAX_KEY = 120       # the longest fact key a reference accepts


def fact_list(ctx) -> list[dict[str, Any]]:
    cfg, store = ctx.config_getter(), ctx.store
    known = set(store.source_ids())
    out: list[dict[str, Any]] = []
    for p in sorted(cfg.plugins, key=lambda x: x.id.lower()):
        if p.id not in known:
            continue
        facts = store.view(p.id).facts
        keys = []
        for k in sorted(facts, key=str):
            k = str(k)
            if len(k) > MAX_KEY or any(c.isspace() for c in k):
                continue
            keys.append({"key": k, "value": visible(str(facts[k]))[:60]})
            if len(keys) >= MAX_KEYS:
                break
        out.append({"source": p.id, "type": p.type, "facts": keys})
    return out


@require("read")
async def facts(request: web.Request) -> web.Response:
    return web.json_response({"sources": fact_list(request.app[CTX])})


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/facts", facts)
