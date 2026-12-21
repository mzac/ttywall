"""``/api/v1/auth/*``: methods, login, logout, me, password."""

from __future__ import annotations

from aiohttp import web

from ttywall.web.auth import (COOKIE, PRINCIPAL, DEFAULT_ADMIN, DEFAULT_PASSWORD, ApiError, Principal,
                              csrf_for, public_open, read_json, require)
from ttywall.web.context import CTX


def set_session_cookie(resp: web.StreamResponse, request: web.Request, raw: str) -> None:
    auth = request.app[CTX].auth
    resp.set_cookie(COOKIE, raw, max_age=int(auth.absolute_timeout), httponly=True, samesite="Lax",
                    secure=auth.is_https(request), path=auth.prefix(request) or "/")


def clear_session_cookie(resp: web.StreamResponse, request: web.Request) -> None:
    auth = request.app[CTX].auth
    resp.del_cookie(COOKIE, path=auth.prefix(request) or "/")


def principal_doc(p: Principal, ctx) -> dict:
    return {"user": {"name": p.name, "role": p.role, "kind": p.kind}, "must_change": p.must_change,
            "csrf_token": p.csrf, "setup_pending": ctx.auth.setup_pending, "config_readonly": ctx.readonly}


@public_open
async def methods(request: web.Request) -> web.Response:
    auth = request.app[CTX].auth
    doc: dict = {"local": True, "setup_pending": auth.setup_pending}
    if auth._proxy_conf() is not None and auth.proxy_peer(request):
        doc["proxy"] = True  # the request came through the authenticating proxy
    if auth.oidc.conf() is not None:
        doc["oidc"] = {"label": auth.oidc.label(), "start": "auth/oidc/start"}
    if auth.setup_pending and not auth.host_allowed_for_default_login(request):
        doc["host_not_allowed"] = auth.request_host(request)[:100]
    elif auth.setup_pending:  # first run (14.2): the default login is shown until it is changed
        doc["default_admin"] = {"username": DEFAULT_ADMIN, "password": DEFAULT_PASSWORD}
    return web.json_response(doc)


@public_open
async def login(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    if not ctx.auth.host_allowed_for_default_login(request):
        raise ApiError(403, "host_not_allowed",
                       "this installation still has the default administrator password, so sign-in is only "
                       "accepted through an IP address or localhost; open the page by IP address or list this "
                       "host name in TTYWALL_ALLOWED_HOSTS")
    body = await read_json(request)
    name, password = body.get("username"), body.get("password")
    if not isinstance(name, str) or not isinstance(password, str) or not name or not password:
        raise ApiError(400, "bad_request", "username and password are required")
    if len(password) > 1024 or len(name) > 256:
        raise ApiError(400, "bad_request", "username or password too long")
    row, raw = await ctx.auth.login(name, password, ctx.auth.client_ip(request))
    old = request.cookies.get(COOKIE)
    if old:  # no session fixation: the previous session, if any, ends
        ctx.auth.delete_session(old)
    resp = web.json_response({"user": {"name": row["name"], "role": row["role"]},
                              "must_change": bool(row["must_change"]), "csrf_token": csrf_for(raw)})
    set_session_cookie(resp, request, raw)
    return resp


@require("read", allow_must_change=True)
async def logout(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    raw = request.cookies.get(COOKIE)
    if raw:
        ctx.auth.delete_session(raw)
    if p.session_hash:  # unsaved page passwords of this session (#415) go with it
        from ttywall.web.pending import PENDING

        request.app[PENDING].drop_owner(p.session_hash)
    ctx.settings.audit(p.name, "logout", None, ctx.auth.client_ip(request))
    resp = web.json_response({"ok": True})
    clear_session_cookie(resp, request)
    return resp


@require("read", allow_must_change=True)
async def me(request: web.Request) -> web.Response:
    return web.json_response(principal_doc(request[PRINCIPAL], request.app[CTX]))


@require("read", allow_must_change=True)
async def password(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    if p.kind != "session":
        raise ApiError(403, "forbidden", "a password is changed from a sign-in session")
    body = await read_json(request)
    cur, new = body.get("current_password"), body.get("new_password")
    if not isinstance(cur, str) or not isinstance(new, str):
        raise ApiError(400, "bad_request", "current_password and new_password are required")
    raw = await ctx.auth.change_password(p, cur, new, ctx.auth.client_ip(request))
    resp = web.json_response({"ok": True, "csrf_token": csrf_for(raw)})
    set_session_cookie(resp, request, raw)
    return resp


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/auth/methods", methods)
    app.router.add_post(prefix + "/auth/login", login)
    app.router.add_post(prefix + "/auth/logout", logout)
    app.router.add_get(prefix + "/auth/me", me)
    app.router.add_post(prefix + "/auth/password", password)
