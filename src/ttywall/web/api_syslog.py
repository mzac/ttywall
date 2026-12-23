"""The live view and the regex tester of a ``syslog`` source (docs/plugins/syslog.md), administrators only.

``GET /api/v1/syslog/{id}/lines`` and ``POST /api/v1/syslog/{id}/regex``. Lines come from the memory of the running
source, already redacted, and go to this one response: never cached (``no-store``), never stored or logged. Opening
the view and testing an expression are audited: who and which source, never a line or the expression.
"""

from __future__ import annotations

import time

from aiohttp import web

from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX

LINES_MAX = 500
REOPEN_AFTER = 300.0        # seconds without a request after which looking again counts as opening it
_SEEN_MAX = 200
SEEN = web.AppKey("syslog_seen", dict)

_NO_STORE = {"Cache-Control": "no-store"}


def plugin_of(ctx, sid: str):
    """The running ``syslog`` instance of this name; 404 otherwise."""
    from ttywall.plugins.syslog import SyslogPlugin

    factory = ctx.store.widget_factories(sid).get("tail")
    plugin = (getattr(factory, "keywords", None) or {}).get("plugin")
    if not isinstance(plugin, SyslogPlugin):
        raise ApiError(404, "not_found", "no running syslog source of this name")
    return plugin


def _audit(ctx, request: web.Request, action: str, sid: str) -> None:
    ctx.settings.audit(request[PRINCIPAL].actor, action, sid, ctx.auth.client_ip(request))


@require("admin")
async def lines(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    sid = request.match_info["id"]
    plugin = plugin_of(ctx, sid)
    try:
        after = max(0, int(request.query.get("after", "0")))
    except ValueError:
        raise ApiError(422, "invalid", "after is a line number", field="after") from None
    # audited when it is opened (decided here, not by anything the caller sends)
    seen = request.app[SEEN]
    who = (request[PRINCIPAL].actor, sid)
    now = time.monotonic()
    if now - seen.get(who, -REOPEN_AFTER) >= REOPEN_AFTER:
        _audit(ctx, request, "syslog_live_view", sid)
    seen[who] = now
    while len(seen) > _SEEN_MAX:
        del seen[next(iter(seen))]
    if after > plugin.buffer.seq:       # the source restarted: its numbering starts again
        after = 0
    return web.json_response({"lines": plugin.recent_lines(after, LINES_MAX), "seq": plugin.buffer.seq,
                              "buffered": len(plugin.buffer.lines), "senders": plugin.sender_rows(),
                              "now": time.time()}, headers=_NO_STORE)


@require("admin")
async def regex_test(request: web.Request) -> web.Response:
    from ttywall.plugins._syslog import pattern_error

    ctx = request.app[CTX]
    sid = request.match_info["id"]
    plugin = plugin_of(ctx, sid)
    body = await read_json(request)
    source = body.get("pattern")
    bad = pattern_error(source)
    if bad:
        raise ApiError(422, "invalid", bad.replace("-", " "), field="pattern")
    _audit(ctx, request, "syslog_regex_test", sid)
    return web.json_response(plugin.try_pattern(source), headers=_NO_STORE)


def add_routes(app: web.Application, prefix: str) -> None:
    app[SEEN] = {}
    app.router.add_get(prefix + "/syslog/{id}/lines", lines)
    app.router.add_post(prefix + "/syslog/{id}/regex", regex_test)
