"""Status and control: ``/api/v1/state``, ``problems``, ``problems/ack``, ``mute``, ``events``."""

from __future__ import annotations

import asyncio
import json
import logging
import time

from aiohttp import web

from ttywall.control.http import build_problems, build_state
from ttywall.core.dashboards import effective_dashboard
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX

log = logging.getLogger("ttywall.web")

MAX_MUTE_MINUTES = 7 * 24 * 60
MAX_ACK_KEYS = 1000
SSE_KEEPALIVE = 15.0
SSE_SHARE_AGE = 1.0  # a state document encoded for a version is reused by the other streams this long
SSE_MIN_GAP = 0.5  # at most two state events per second per stream


def mqtt_word(status: dict | None) -> str:
    """The MQTT bridge's state in one word: no host and no error text, which are Settings."""
    if status is None:
        return "not running"
    if not status.get("configured", True):
        return "not configured"
    return "connected" if status.get("connected") else "disconnected"


def state_doc(ctx) -> dict:
    cfg = ctx.config_getter()
    doc = build_state(cfg, ctx.store, ctx.registry)
    paired = {r.id: r for r in ctx.displays.list()} if ctx.displays is not None else {}
    for d in doc["displays"]:  # what the Overview rows show
        row = paired.get(d["id"])
        dash = effective_dashboard(cfg, ctx.store.display_state(d["id"]), d["id"])
        d["paired"] = row is not None
        d["name"] = row.public()["name"] if row is not None else d["id"]
        d["enabled"] = bool(row.public()["enabled"]) if row is not None else True
        d["dashboard"] = dash.id if dash else None
    doc["mqtt"] = mqtt_word(ctx.mqtt_status() if ctx.mqtt_status else None)
    return doc


def _live_key(payload: str) -> str:
    """What can change without a new store version and is shown live (MQTT, displays, source states)."""
    d = json.loads(payload)
    return json.dumps([d["mqtt"], d["displays"], [[s["id"], s["state"]] for s in d["sources"]], d["muted_until"]])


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
    version, sent = -1, ""
    try:
        while True:
            v = await _next_version(ctx, version)
            if v is None:
                break
            p = ctx.auth.principal(request)
            if p is None or not p.allows("read") or p.must_change:
                break
            payload = state_payload(ctx)
            if v != version or _live_key(payload) != _live_key(sent):  # else looked at again each keep-alive
                version, sent = v, payload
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
