"""``/api/v1/timers``: the timers the ``timer`` sources define and what runs now, and the commands (#105).

``GET`` (read): every timer with its state, time left, progress and who touched it last. ``POST
/timers/<source>/<id>/<action>`` (control): ``start`` (optional ``seconds``), ``pause``, ``resume``, ``cancel``, ``add``
(``seconds``), ``label``. ``POST /timers/quick`` (control): ``{"label", "minutes"|"seconds", "source"?}``. Every command
goes through the controller (the same one MQTT uses), is stamped with who gave it and is audited. Definitions are
edited like any source (``PUT /plugins/<id>``, option ``timers``)."""
from __future__ import annotations

import time
from typing import Any

from aiohttp import web

from ttywall.control.controller import command_source
from ttywall.core import timers as T
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX, visible


def _engine(ctx) -> Any:
    eng = getattr(ctx.controller, "timers", None)
    if eng is None:
        raise ApiError(404, "not_found", "timers are not available")
    return eng


def timer_docs(ctx) -> list[dict[str, Any]]:
    eng = _engine(ctx)
    now = eng.clock()
    out = []
    for src in eng.sources():
        for d in eng.defs(src):
            r = eng.row(d, now)
            v = T.describe(r, now)
            out.append({
                "key": d.key, "source": d.source, "id": d.id, "label": visible(str(r["label"])), "kind": d.kind,
                "quick": d.quick, "state": v["state"], "value": round(v["value"], 1), "text": v["text"],
                "progress": v["progress"], "end": r.get("end"), "duration": r.get("duration"),
                "repeat": d.repeat, "target": d.target, "role": d.role,
                "by": visible(str(r.get("by") or "")), "at": r.get("at"),
                "actions": [] if d.kind == "countdown" else ["start", "pause", "resume", "cancel", "label"]
                + ([] if d.kind == "stopwatch" else ["add"]),
            })
    return out


@require("read")
async def timers(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    eng = _engine(ctx)
    return web.json_response({
        "timers": timer_docs(ctx), "now": eng.clock(), "time": time.time(),
        "sources": sorted(p.id for p in cfg.plugins if p.type == "timer"),
        "events": [e.doc() for e in eng.events[-10:]]})


def _error(e: T.TimerError) -> ApiError:
    status = {"unknown_timer": 404, "bad_state": 409, "too_many": 409}.get(e.code, 422 if e.code == "bad_value" else 400)
    return ApiError(status, e.code, e.message)


@require("control")
async def timer_action(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    _engine(ctx)
    key = f"{request.match_info['source']}/{request.match_info['id']}"
    action = request.match_info["action"]
    body = await read_json(request) if request.can_read_body else {}
    value = body.get("label") if action == "label" else body.get("seconds")
    if action == "start" and value is None and body.get("minutes") is not None:
        m = body["minutes"]
        value = float(m) * 60 if isinstance(m, (int, float)) and not isinstance(m, bool) else "x"
    try:
        with command_source(f"{p.via} ({p.actor})"):
            row = ctx.controller.timer_command(key, action, value)
    except T.TimerError as e:
        raise _error(e) from None
    ctx.settings.audit(p.actor, "timer_command", f"{key}: {action}", ctx.auth.client_ip(request))
    return web.json_response({"ok": True, "state": row.get("state")})


@require("control")
async def timer_quick(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    _engine(ctx)
    body = await read_json(request)
    secs = body.get("seconds")
    if secs is None and isinstance(body.get("minutes"), (int, float)) and not isinstance(body["minutes"], bool):
        secs = body["minutes"] * 60
    label, source = body.get("label", "Timer"), body.get("source")
    if secs is None or not isinstance(label, str) or not (source is None or isinstance(source, str)):
        raise ApiError(400, "bad_request", 'send {"label": "...", "minutes": 5} (or "seconds")')
    try:
        with command_source(f"{p.via} ({p.actor})"):
            row = ctx.controller.quick_timer(label, secs, source=source)
    except T.TimerError as e:
        raise _error(e) from None
    ctx.settings.audit(p.actor, "timer_quick", row["key"], ctx.auth.client_ip(request))
    return web.json_response({"ok": True, "key": row["key"]}, status=201)


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/timers", timers)
    app.router.add_post(prefix + "/timers/quick", timer_quick)
    app.router.add_post(prefix + "/timers/{source}/{id}/{action}", timer_action)
