"""Inbound webhooks (#151, docs/webhooks.md).

* ``POST /api/v1/hooks/<id>/<secret>``: the delivery. Public (the secret is the credential), JSON only, 64 KiB, rate
  limited; it is a command, not a settings change, so ``TTYWALL_CONFIG_READONLY`` does not stop it.
* ``/api/v1/webhooks...``: the hooks as settings objects (admin): list, create/replace, delete, regenerate the secret,
  signing secret, test. The secret is returned once, when a hook is created or regenerated, and kept hashed.
"""
from __future__ import annotations

import secrets as _secrets
from typing import Any

from aiohttp import web

from ttywall.config import ConfigError
from ttywall.core import webhooks as W
from ttywall.settings.secrets import NeedsReentry
from ttywall.settings.store import LockedError
from ttywall.web.api_write import _audit, _changed, _fail, guard_locked, guard_readonly
from ttywall.web.auth import PRINCIPAL, ApiError, public, read_json, require
from ttywall.web.context import CTX

KIND = "webhooks"
FIELDS = {"title", "enabled", "preset", "allow_ips", "rate", "rules"}


def make_hub(ctx, metrics: Any = None) -> W.WebhookHub:
    def signing(hid: str) -> str | None:
        try:
            return ctx.settings.get_secret(KIND, hid, W.SECRET_NAME)
        except NeedsReentry:
            return _secrets.token_hex(16)  # unreadable: nobody can sign it, so every delivery is refused

    return W.WebhookHub(ctx.store, ctx.controller, ctx.config_getter, signing_secret=signing,
                        audit=lambda a, act, t, ip: ctx.settings.audit(a, act, t, ip), metrics=metrics)


def get_hub(request: web.Request) -> W.WebhookHub:
    ctx = request.app[CTX]
    if ctx.webhooks is None:
        from ttywall.control.http import _METRICS

        ctx.webhooks = make_hub(ctx, request.app.get(_METRICS))
    return ctx.webhooks


def _url_path(hid: str, secret: str = "<secret>") -> str:
    return f"/api/v1/hooks/{hid}/{secret}"


def _public_doc(ctx, hub: W.WebhookHub, row) -> dict[str, Any]:
    doc = {k: v for k, v in row.doc.items() if k != "secret_sha256"}
    return {"id": row.id, "doc": doc, "origin": row.origin, "locked": row.locked, "has_secret": bool(row.doc.get("secret_sha256")),
            "signing": ctx.settings.secret_names(KIND, row.id) != [], "url": _url_path(row.id),
            "deliveries": hub.recent(row.id)}


def _check_refs(ctx, doc: dict[str, Any]) -> None:
    cfg = ctx.config_getter()
    for i, rule in enumerate(doc.get("rules") or ()):
        do = rule.get("do") if isinstance(rule, dict) else None
        if not isinstance(do, dict):
            continue
        if isinstance(do.get("page"), str) and do["page"] not in cfg.pages:
            raise ApiError(422, "invalid", f"rules[{i}].do.page: unknown page {do['page']!r}", field=f"rules.{i}.do.page")
        if isinstance(do.get("dashboard"), str) and do["dashboard"] not in cfg.dashboards:
            raise ApiError(422, "invalid", f"rules[{i}].do.dashboard: unknown dashboard {do['dashboard']!r}",
                           field=f"rules.{i}.do.dashboard")


@require("admin")
async def hooks_list(request: web.Request) -> web.Response:
    ctx, hub = request.app[CTX], get_hub(request)
    return web.json_response({"webhooks": [_public_doc(ctx, hub, r) for r in ctx.settings.list_objects(KIND)],
                              "presets": W.PRESETS, "limits": {"body_bytes": W.MAX_BODY, "rate_default": W.DEFAULT_RATE,
                                                               "signature_header": W.SIGNATURE_HEADER}})


@require("admin")
async def hook_put(request: web.Request) -> web.Response:
    ctx, hub = request.app[CTX], get_hub(request)
    guard_readonly(ctx)
    hid = request.match_info["id"]
    if not W.HOOK_ID.match(hid):
        raise ApiError(422, "invalid", "id: letters, digits, '-', '_' and '.' (at most 40, starting with a letter or digit)")
    cur = ctx.settings.get_object(KIND, hid)
    guard_locked(f"webhook {hid!r}", cur.origin if cur else None)
    body = await read_json(request)
    extra = set(body) - FIELDS
    if extra:
        raise ApiError(422, "invalid", "unknown field " + ", ".join(sorted(extra)) +
                       " (the secret is made by the server: use regenerate)")
    doc = dict(body)
    _check_refs(ctx, doc)
    secret = None
    if cur is not None and cur.doc.get("secret_sha256"):
        doc["secret_sha256"] = cur.doc["secret_sha256"]
    else:
        secret = W.new_secret()
        doc["secret_sha256"] = W.secret_hash(secret)
    try:
        ctx.settings.put_object(KIND, hid, doc, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e, prefix=(KIND, hid)) from None
    _audit(ctx, request, "webhook_edit" if cur else "webhook_add", hid)
    await _changed(ctx)
    out = _public_doc(ctx, hub, ctx.settings.get_object(KIND, hid))
    if secret:
        out["secret"] = secret
        out["url"] = _url_path(hid, secret)
    return web.json_response(out, status=200 if cur else 201)


@require("admin")
async def hook_delete(request: web.Request) -> web.Response:
    ctx, hub = request.app[CTX], get_hub(request)
    guard_readonly(ctx)
    hid = request.match_info["id"]
    cur = ctx.settings.get_object(KIND, hid)
    if cur is None:
        raise ApiError(404, "not_found", "no such webhook")
    guard_locked(f"webhook {hid!r}", cur.origin)
    try:
        ctx.settings.delete_object(KIND, hid, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    try:  # a new hook with this id must not inherit the old signing secret
        ctx.settings.delete_secret(KIND, hid, W.SECRET_NAME, actor=request[PRINCIPAL].actor)
    except KeyError:
        pass
    hub.forget(hid)
    _audit(ctx, request, "webhook_delete", hid)
    await _changed(ctx)
    return web.json_response({"deleted": hid})


@require("admin")
async def hook_regenerate(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    hid = request.match_info["id"]
    cur = ctx.settings.get_object(KIND, hid)
    if cur is None:
        raise ApiError(404, "not_found", "no such webhook")
    guard_locked(f"webhook {hid!r}", cur.origin)
    secret = W.new_secret()
    try:
        ctx.settings.put_object(KIND, hid, {**cur.doc, "secret_sha256": W.secret_hash(secret)},
                                actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e, prefix=(KIND, hid)) from None
    _audit(ctx, request, "webhook_regenerate", hid)
    await _changed(ctx)
    return web.json_response({"id": hid, "secret": secret, "url": _url_path(hid, secret)})


@require("admin")
async def signing_put(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    hid = request.match_info["id"]
    if ctx.settings.get_object(KIND, hid) is None:
        raise ApiError(404, "not_found", "no such webhook")
    body = await read_json(request)
    value = body.get("value")
    generated = False
    if value is None and body.get("generate"):
        value, generated = _secrets.token_hex(24), True
    if not isinstance(value, str) or not (8 <= len(value) <= 200):
        raise ApiError(422, "invalid", 'send {"value": "<8 to 200 characters>"} or {"generate": true}', field="value")
    ctx.settings.set_secret(KIND, hid, W.SECRET_NAME, value, actor=request[PRINCIPAL].actor)
    _audit(ctx, request, "webhook_signing_set", hid)
    return web.json_response({"id": hid, "signing": True, **({"signing_secret": value} if generated else {})})


@require("admin")
async def signing_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    hid = request.match_info["id"]
    try:
        ctx.settings.delete_secret(KIND, hid, W.SECRET_NAME, actor=request[PRINCIPAL].actor)
    except KeyError:
        raise ApiError(404, "not_found", "no signing secret is set") from None
    _audit(ctx, request, "webhook_signing_delete", hid)
    return web.json_response({"id": hid, "signing": False})


@require("admin")
async def hook_test(request: web.Request) -> web.Response:
    """Run a body through the rules of a hook as an administrator would see it. ``{"body": {...}, "run": false}``:
    without ``run`` nothing is commanded (a dry run); with it the actions happen, as for a real delivery."""
    ctx, hub = request.app[CTX], get_hub(request)
    hid = request.match_info["id"]
    hook = ctx.config_getter().webhooks.get(hid)
    if hook is None:
        raise ApiError(404, "not_found", "no such webhook (or it is not valid yet)")
    req = await read_json(request)
    body = req.get("body")
    if not isinstance(body, dict):
        raise ApiError(422, "invalid", "body: the JSON object a sender would post", field="body")
    run = bool(req.get("run"))
    if run:
        guard_cmd = request[PRINCIPAL]
        if not guard_cmd.allows("control"):
            raise ApiError(403, "forbidden", "this needs the control role")
    out = hub.process(hook, body, ip=ctx.auth.client_ip(request), run=run)
    if run:
        _audit(ctx, request, "webhook_test", hid)
    return web.json_response({"run": run, **out})


@public
async def hook_receive(request: web.Request) -> web.Response:
    ctx, hub = request.app[CTX], get_hub(request)
    ip = ctx.auth.client_ip(request)
    try:
        if request.content_length is not None and request.content_length > W.MAX_BODY:
            raise W.Refused(413, "too_large", f"the body is over {W.MAX_BODY // 1024} KiB", "too_large")
        raw = bytearray()  # one read() returns what is buffered, not the whole body: read until the end or the cap
        while len(raw) <= W.MAX_BODY:
            chunk = await request.content.read(W.MAX_BODY + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
        raw = bytes(raw)
        out = hub.receive(request.match_info["id"], request.match_info["secret"], raw, ip=ip,
                          signature=request.headers.get(W.SIGNATURE_HEADER))
    except W.Refused as r:
        if r.result == "too_large" and r.hook == "-":
            hub._count("-", "too_large")
        hdr = {"Retry-After": str(r.retry)} if r.retry else None
        raise ApiError(r.status, r.code, r.message, headers=hdr) from None
    return web.json_response(out)


@require("admin")
async def presets(request: web.Request) -> web.Response:
    return web.json_response({"presets": W.PRESETS})


hook_receive.cross_site_ok = True  # the secret in the URL is the credential, not a cookie: senders may set Origin


def add_routes(app: web.Application, prefix: str) -> None:
    r = app.router
    r.add_post(prefix + "/hooks/{id}/{secret}", hook_receive)
    r.add_get(prefix + "/webhooks", hooks_list)
    r.add_put(prefix + "/webhooks/{id}", hook_put)
    r.add_delete(prefix + "/webhooks/{id}", hook_delete)
    r.add_post(prefix + "/webhooks/{id}/regenerate", hook_regenerate)
    r.add_put(prefix + "/webhooks/{id}/signing-secret", signing_put)
    r.add_delete(prefix + "/webhooks/{id}/signing-secret", signing_delete)
    r.add_post(prefix + "/webhooks/{id}/test", hook_test)
