"""The message board (#130, docs/messages.md): ``GET/POST /api/v1/messages``, ``DELETE /api/v1/messages[/{id}]``.

Reading needs ``read`` (a viewer account or a read token), posting and deleting ``control``. Every post and delete is
audited; the board limits what one origin may post (``core/messages.py``). Posting is not a configuration change:
it works with ``TTYWALL_CONFIG_READONLY`` too (the messages live in the runtime state)."""
from __future__ import annotations

import time

from aiohttp import web

from ttywall.core import messages as M
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX

FIELDS = {"text", "title", "severity", "ttl", "until", "target", "flash", "bell"}


def _limits() -> dict:
    return {"max_text": M.MAX_TEXT, "max_title": M.MAX_TITLE, "default_ttl": M.DEFAULT_TTL, "max_ttl": M.MAX_TTL,
            "severities": list(M.SEVERITIES), "rate": f"{M.RATE_COUNT} per {int(M.RATE_WINDOW)} s per origin"}


def message_docs(ctx) -> list[dict]:
    return [m.public() for m in ctx.store.messages.active()]


@require("read")
async def messages_list(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return web.json_response({"messages": message_docs(ctx), "limits": _limits(), "now": time.time()})


@require("control")
async def message_post(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    body = await read_json(request)
    extra = set(body) - FIELDS
    if extra:
        raise ApiError(422, "invalid", "unknown field " + ", ".join(sorted(extra)) + " (known: " + ", ".join(sorted(FIELDS)) + ")")
    try:
        m = ctx.controller.post_message(body.get("text"), by=p.actor, origin={"session": "web", "mcp": "mcp"}.get(p.kind, "api"),
                                        config=ctx.config_getter(), audit=False,
                                        **{k: body[k] for k in FIELDS - {"text"} if k in body})
    except M.MessageRefused as e:
        raise ApiError(e.status, e.code, e.message, headers={"Retry-After": "10"} if e.status == 429 else None) from None
    ctx.settings.audit(p.actor, "message_post", f"{m.id} {m.severity} -> {m.target}", ctx.auth.client_ip(request))
    return web.json_response(m.public(), status=201)


@require("control")
async def message_delete(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    mid = request.match_info["id"]
    if not ctx.controller.delete_message(mid, by=p.actor, audit=False):
        raise ApiError(404, "not_found", "no such message (it may have expired)")
    ctx.settings.audit(p.actor, "message_delete", mid, ctx.auth.client_ip(request))
    return web.json_response({"ok": True})


@require("control")
async def messages_clear(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    n = ctx.controller.clear_messages(by=p.actor, audit=False)
    ctx.settings.audit(p.actor, "message_clear", f"{n} message(s)", ctx.auth.client_ip(request))
    return web.json_response({"ok": True, "deleted": n})


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/messages", messages_list)
    app.router.add_post(prefix + "/messages", message_post)
    app.router.add_delete(prefix + "/messages", messages_clear)
    app.router.add_delete(prefix + "/messages/{id}", message_delete)
