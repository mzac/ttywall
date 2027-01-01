"""Mounts the web application (pages + ``/api/v1``) on the aiohttp application that also serves the probes.

``mount_web(app, ctx)`` is the only entry point. Order of middlewares: ``error_middleware`` (JSON errors under
``/api/``), then the authentication middleware. Response headers are added by a signal so that streams and
error responses carry them too.
"""

from __future__ import annotations

from aiohttp import web

from ttywall.web import api_auth, api_backup, api_boards, api_cameras, api_config, api_displays, api_facts, api_incidents, api_layout, api_messages, api_rename, api_status, api_syslog, api_templates, api_timers, api_users, api_walls, api_webhooks, api_write, mcp, oidc, openapi, pages
from ttywall.web.auth import error_middleware, make_auth_middleware
from ttywall.web.context import CTX, JINJA, WebContext

API = "/api/v1"
_CSP_HEAD = "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
_CSP_TAIL = "base-uri 'none'; form-action 'self'"
CSP = _CSP_HEAD + "frame-ancestors 'none'; " + _CSP_TAIL
CSP_INGRESS = _CSP_HEAD + _CSP_TAIL  # Home Assistant frames the panel: no frame-ancestors, no X-Frame-Options


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "same-origin")
    if request.path.startswith("/static/") or request.path in ("/livez", "/readyz", "/metrics"):
        return
    ctx = request.app.get(CTX)
    if ctx is not None and ctx.auth.is_ingress(request):
        h.setdefault("Content-Security-Policy", CSP_INGRESS)
    else:
        h.setdefault("Content-Security-Policy", CSP)
        h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Cache-Control", "no-store")


def mount_web(app: web.Application, ctx: WebContext) -> None:
    from ttywall.web.pages import make_env

    app[CTX] = ctx
    app[JINJA] = make_env()
    from ttywall.web.pending import PENDING, PendingSecrets

    app[PENDING] = PendingSecrets()  # unsaved page passwords (#415), memory only
    app.middlewares.append(error_middleware)
    app.middlewares.append(make_auth_middleware(ctx.auth))
    app.on_response_prepare.append(_headers)

    async def _closing(_app: web.Application) -> None:
        ctx.closing.set()  # ends event streams, else aiohttp waits shutdown_timeout for each of them

    app.on_shutdown.append(_closing)
    for mod in (api_auth, api_boards, api_status, api_config, api_displays, api_write, api_layout, api_rename, api_backup, api_users, api_cameras, api_facts, api_incidents, api_messages, api_syslog, api_templates, api_timers, api_walls, api_webhooks, oidc, openapi):
        mod.add_routes(app, API)
    mcp.add_routes(app)  # /mcp (#274): 404 unless general.mcp is on
    # the PoC's /api/state stays one release as an alias of /api/v1/state (now behind sign-in)
    app.router.add_get("/api/state", api_status.state)
    pages.add_routes(app)
