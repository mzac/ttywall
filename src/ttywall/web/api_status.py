"""Status and control: ``/api/v1/state``, ``problems``, ``problems/ack``, ``mute``, ``events``."""

from __future__ import annotations

import asyncio
import json
import logging
import time

from aiohttp import web

from ttywall.control.http import build_problems, build_state
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX

log = logging.getLogger("ttywall.web")

MAX_MUTE_MINUTES = 7 * 24 * 60
MAX_ACK_KEYS = 1000
SSE_KEEPALIVE = 15.0
SSE_SHARE_AGE = 1.0  # a state document encoded for a version is reused by the other streams this long
SSE_MIN_GAP = 0.5  # at most two state events per second per stream


def state_doc(ctx) -> dict:
    return build_state(ctx.config_getter(), ctx.store, ctx.registry)


def state_payload(ctx) -> str:
    """The encoded state document, built once per store version for all open event streams (the age limit keeps
    ``now``, starting sources and the display status close to current)."""
    mono, version = time.monotonic(), ctx.store.version
    c = ctx.state_cache
    if c is not None and c[0] == version and mono - c[1] < SSE_SHARE_AGE:
        return c[2]
    payload = json.dumps(state_doc(ctx), separators=(",", ":"))
    ctx.state_cache = (version, mono, payload)
    return payload


@require("read")
async def state(request: web.Request) -> web.Response:
    return web.json_response(state_doc(request.app[CTX]))


@require("read")
async def problems(request: web.Request) -> web.Response:
    return web.json_response(build_problems(request.app[CTX].store))


@require("control")
async def ack(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    body = await read_json(request)
    addr = ctx.auth.client_ip(request)
    if body.get("all") is True:
        before = ctx.store.counts()["unacked"]
        ctx.controller.ack_all()
        ctx.settings.audit(p.actor, "ack_all", None, addr)
        return web.json_response({"acked": before, "unknown": []})
    keys = body.get("keys")
    if not isinstance(keys, list) or not keys or len(keys) > MAX_ACK_KEYS or not all(isinstance(k, str) for k in keys):
        raise ApiError(400, "bad_request", 'send {"keys": [...]} or {"all": true}')
    found = set(ctx.controller.ack_many(keys))
    unknown = [k for k in keys if k not in found]
    ctx.settings.audit(p.actor, "ack", f"{len(keys) - len(unknown)} problem(s)", addr)
    return web.json_response({"acked": len(keys) - len(unknown), "unknown": unknown})


@require("control")
async def unack(request: web.Request) -> web.Response:
    """Take back ttywall's own acknowledgement; an upstream one stays."""
    ctx, p = request.app[CTX], request[PRINCIPAL]
    keys = (await read_json(request)).get("keys")
    if not isinstance(keys, list) or not keys or len(keys) > MAX_ACK_KEYS or not all(isinstance(k, str) for k in keys):
        raise ApiError(400, "bad_request", 'send {"keys": [...]}')
    found = set(ctx.controller.unack_many(keys))
    unknown = [k for k in keys if k not in found]
    ctx.settings.audit(p.actor, "unack", f"{len(found)} problem(s)", ctx.auth.client_ip(request))
    return web.json_response({"unacked": len(found), "unknown": unknown})


@require("control")
async def mute(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    body = await read_json(request) if request.can_read_body else {}
    minutes = body.get("minutes")
    if minutes is None:
        minutes = ctx.store.policy.mute_default / 60
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 < minutes <= MAX_MUTE_MINUTES:
        raise ApiError(400, "bad_request", f"minutes must be a number from 0 to {MAX_MUTE_MINUTES}")
    ctx.controller.mute(float(minutes))
    ctx.settings.audit(p.actor, "mute", f"{minutes:g} min", ctx.auth.client_ip(request))
    return web.json_response({"muted_until": ctx.store.muted_until})


@require("control")
async def unmute(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    ctx.controller.unmute()
    ctx.settings.audit(p.actor, "unmute", None, ctx.auth.client_ip(request))
    return web.json_response({"muted_until": None})


async def _next_version(ctx, version: int) -> int | None:
    """The store version after ``version`` (or the same one after the keep-alive interval); None when the
    server is shutting down."""
    if ctx.closing.is_set():
        return None
    if version < 0:
        return ctx.store.version
    changed = asyncio.ensure_future(ctx.store.wait_changed(version, SSE_KEEPALIVE))
    closing = asyncio.ensure_future(ctx.closing.wait())
    try:
        await asyncio.wait((changed, closing), return_when=asyncio.FIRST_COMPLETED)
    finally:
        changed.cancel()
        closing.cancel()
    if ctx.closing.is_set() or not changed.done() or changed.cancelled():
        return None
    return changed.result()


@require("read")
async def events(request: web.Request) -> web.StreamResponse:
    """Server-sent events: ``event: state`` with the /state document whenever something changed. Ends when
    the session or token stops being valid (logout, password change, revoke, expiry) and at shutdown."""
    ctx = request.app[CTX]
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store",
                                       "X-Accel-Buffering": "no"})
    await resp.prepare(request)
    version = -1
    try:
        while True:
            v = await _next_version(ctx, version)
            if v is None:
                break
            p = ctx.auth.principal(request)
            if p is None or not p.allows("read") or p.must_change:
                break
            if v != version:
                version = v
                payload = state_payload(ctx)
                await resp.write(f"event: state\ndata: {payload}\n\n".encode())
                await asyncio.sleep(SSE_MIN_GAP)
            else:
                await resp.write(b": keepalive\n\n")
    except ConnectionResetError:
        pass
    return resp


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/state", state)
    app.router.add_get(prefix + "/problems", problems)
    app.router.add_post(prefix + "/problems/ack", ack)
    app.router.add_post(prefix + "/problems/unack", unack)
    app.router.add_post(prefix + "/mute", mute)
    app.router.add_delete(prefix + "/mute", unmute)
    app.router.add_get(prefix + "/events", events)
