"""``GET /api/v1/facts``: the facts the configured sources publish now, for the fact picker in source forms (#408).

Read-only view of the store: per source its id, type and the keys of its single-value facts (text, number, true/false)
with a short text of the value (bounded); lists and mappings are left out (a reference needs one value, and their text
could be large). Nothing is stored; a source not yet collected lists no facts."""
from __future__ import annotations

from typing import Any

from aiohttp import web

from ttywall.config import plugins_with_builtin
from ttywall.web.auth import require
from ttywall.web.context import CTX, visible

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


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/facts", facts)
