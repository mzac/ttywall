"""``/api/v1/boards``: the boards the ``board`` sources define, their values and the changes (#812).

``GET`` (read): every board with its fields and values. Changing needs ``control`` and is never open to a viewer account
(``may_operate``). ``POST /boards/<source>/<id>/<action>``: ``set``
(``field``, ``value``), ``inc`` / ``dec`` (``field``, optional ``value`` = how much), ``next`` / ``prev``, ``clear``,
``add`` (``field``, ``value`` = a row), ``remove`` (``field``, optional ``value`` = row number from 0, first cell or the whole row),
``reset``, ``undo``, and of a scoreboard ``clock`` (``value``: start, stop, toggle, reset or a time) and ``next_period``; of a counter
``order``, ``call`` and ``collect`` (``value``: an order number; without one the next, the one waiting longest and the
one ready longest); of a household ``done`` and ``swap`` (``value``: a task's number or name); of due dates ``done``
(``value``: a row's name or id).
``POST /boards/<source>/<id>/import`` (control): ``{"field", "text", "mode", "dry_run"}`` (a dry
run unless ``dry_run`` is false). Every change goes through the controller (the same one MQTT and the keys use) and is
audited without free text. Values are runtime state, not configuration: they change with
``TTYWALL_CONFIG_READONLY`` too. The boards themselves are edited like any source (``PUT /plugins/<id>``)."""
from __future__ import annotations

from typing import Any

from aiohttp import web

from ttywall.core import boards as B
from ttywall.web.auth import PRINCIPAL, ApiError, Principal, read_json, require
from ttywall.web.context import CTX


def may_operate(p: Principal) -> bool:
    """A board is changed by an administrator, or with an API token of scope ``control``; never by a viewer account
    (which holds ``control`` for acknowledging, timers and messages)."""
    return p.allows("control") and not (p.kind == "session" and p.role != "admin")


def _operator(request: web.Request) -> Principal:
    p = request[PRINCIPAL]
    if not may_operate(p):
        raise ApiError(403, "forbidden", "a viewer account cannot change boards")
    return p


def _engine(ctx) -> Any:
    eng = getattr(ctx.controller, "boards", None)
    if eng is None:
        raise ApiError(404, "not_found", "boards are not available")
    return eng


def _error(e: B.BoardError) -> ApiError:
    return ApiError(e.status, e.code, e.message, headers={"Retry-After": "10"} if e.status == 429 else None)


def _origin(kind: str) -> str:
    return {"session": "web", "mcp": "mcp"}.get(kind, "api")


@require("read")
async def boards_list(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    eng = _engine(ctx)
    return web.json_response({
        "boards": eng.rows(), "now": eng.clock(),
        "sources": sorted(p.id for p in ctx.config_getter().plugins if p.type == "board"),
        "limits": {"max_text": B.MAX_TEXT, "max_cell": B.MAX_CELL, "max_rows": B.MAX_ROWS, "max_import": B.MAX_IMPORT}})


def _key(request: web.Request) -> str:
    return f"{request.match_info['source']}/{request.match_info['id']}"


@require("control")
async def board_action(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], _operator(request)
    eng = _engine(ctx)
    action = request.match_info["action"]
    if action not in B.ACTIONS:
        raise ApiError(404, "not_found", "no such action: " + ", ".join(B.ACTIONS))
    body = await read_json(request) if request.can_read_body else {}
    extra = set(body) - {"field", "value"}
    if extra:
        raise ApiError(422, "invalid", "unknown field " + ", ".join(sorted(extra)) + " (known: field, value)")
    field = body.get("field")
    if action not in B.BOARD_ACTIONS and not isinstance(field, str):
        raise ApiError(422, "invalid", "field: which field of the board")
    if action == "clock" and not isinstance(body.get("value"), (str, type(None))):
        raise ApiError(422, "invalid", "value: start, stop, toggle, reset or a time like 07:30")
    if action == "set" and "value" not in body:
        raise ApiError(422, "invalid", "value: what to set it to (clear empties it)")
    origin = _origin(p.kind)
    try:
        out = ctx.controller.board_command(_key(request), action, field, body.get("value"), by=p.actor, origin=origin,
                                           audit=False)
        if out["changed"]:
            ctx.settings.audit(p.actor, f"board_{action}", ctx.controller.board_audit_text(out, origin),
                               ctx.auth.client_ip(request))
        board = eng.row(eng.get(out["key"]))
    except B.BoardError as e:
        raise _error(e) from None
    return web.json_response({"ok": True, "changed": out["changed"], "board": board})


@require("control")
async def board_import(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], _operator(request)
    _engine(ctx)
    body = await read_json(request)
    field, mode, dry = body.get("field"), body.get("mode", "replace"), body.get("dry_run", True)
    extra = set(body) - {"field", "text", "mode", "dry_run"}
    if extra or not isinstance(field, str) or not isinstance(dry, bool):
        raise ApiError(422, "invalid", 'send {"field": "...", "text": "...", "mode": "replace|append", "dry_run": true}')
    origin = _origin(p.kind)
    try:
        out = ctx.controller.board_import(_key(request), field, body.get("text"), mode=mode, dry_run=dry, by=p.actor,
                                          origin=origin, audit=False)
    except B.BoardError as e:
        raise _error(e) from None
    if out["changed"]:
        ctx.settings.audit(p.actor, "board_import", f"{out['key']} {field} {mode} {out['read']} row(s) ({origin})",
                           ctx.auth.client_ip(request))
    return web.json_response(out)


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/boards", boards_list)
    app.router.add_post(prefix + "/boards/{source}/{id}/import", board_import)
    app.router.add_post(prefix + "/boards/{source}/{id}/{action}", board_action)
