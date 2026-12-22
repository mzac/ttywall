"""``POST /api/v1/{plugins,dashboards,themes,schedules}/{id}/rename`` (#230): ``{"to": "<new name>"}`` renames the
object and every reference to it (``settings/rename.py``), ``"dry_run": true`` only says what would change. Pages have
their own route in ``api_layout``."""

from __future__ import annotations

from aiohttp import web

from ttywall.config import ConfigError
from ttywall.core.renamestate import move_runtime
from ttywall.settings.rename import NAME_RE, NAME_RULE, NameTaken, rename
from ttywall.settings.store import LockedError
from ttywall.web.api_write import _audit, _changed, _fail, _truthy, guard_locked, guard_readonly
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX

_AUDIT = {"plugins": "source", "dashboards": "dashboard", "themes": "theme", "schedules": "schedule"}


def _rename(kind: str):
    label = _AUDIT[kind]

    @require("admin")
    async def handler(request: web.Request) -> web.Response:
        ctx = request.app[CTX]
        body = await read_json(request)
        new = body.get("to") if isinstance(body, dict) else None
        dry = _truthy(body.get("dry_run")) if isinstance(body, dict) else False
        if not dry:
            guard_readonly(ctx)
        old = request.match_info["id"]
        if not isinstance(new, str) or not NAME_RE[kind].match(new):
            raise ApiError(422, "invalid", f"to: {NAME_RULE[kind]}", field="to")
        cur = ctx.settings.get_object(kind, old)
        if cur is None:
            raise ApiError(404, "not_found", f"no such {label}")
        guard_locked(f"{label} {old!r}", cur.origin)
        try:  # no await from here to the runtime move: nothing may apply the new configuration in between
            res = rename(ctx.settings, kind, old, new, actor=request[PRINCIPAL].actor, dry_run=dry)
        except LockedError as e:
            raise ApiError(409, "managed_by_file", str(e)) from None
        except NameTaken as e:
            raise ApiError(409, "exists", str(e), field="to") from None
        except (ConfigError, KeyError) as e:
            raise _fail(e) from None
        if not dry and new != old:
            move_runtime(kind, old, new, store=ctx.store, webhooks=ctx.webhooks)
            _audit(ctx, request, f"{label}_rename", f"{old} -> {new}")
            await _changed(ctx)
        return web.json_response({"id": old if dry else new, "updated": res.updated, "warnings": res.warnings,
                                  "dry_run": dry})

    return handler


def add_routes(app: web.Application, prefix: str) -> None:
    for kind in _AUDIT:
        app.router.add_post(f"{prefix}/{kind}/{{id}}/rename", _rename(kind))
