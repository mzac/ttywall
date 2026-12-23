"""``/api/v1/templates``: built-in templates with roles (#144, ``ttywall.core.templates``). ``GET`` lists them with the
sources that can fill each role; ``POST /templates/{id}/instantiate`` writes the pages and the dashboard as normal,
editable objects (admin; ``dry_run`` only reports what would be created). Nothing is overwritten: a name in use is a 409."""
from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from ttywall.config import ConfigError
from ttywall.core import templates as T
from ttywall.settings.store import LockedError
from ttywall.web.api_write import _audit, _changed, _fail, _import_layouts_valid, _truthy, guard_readonly
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX


def _entities(ctx, source: dict[str, Any], device_class: str | None) -> list[dict[str, Any]]:
    """The sensors of one source that have this device class, from what the source has published (nothing is asked)."""
    sid = source["id"]
    if sid not in ctx.store.source_ids():
        return []
    facts = ctx.store.view(sid).facts
    out = []
    for key, val in facts.items():
        if key.startswith("entity/sensor.") and key.endswith("/class") and val == device_class:
            eid = key[len("entity/"):-len("/class")]
            out.append({**source, "id": f"{sid}/{eid}", "label": f"{facts.get(f'entity/{eid}/name') or eid} ({sid})"})
    return sorted(out, key=lambda e: e["label"].lower())


def _describe(ctx, doc: dict[str, Any]) -> dict[str, Any]:
    rows = ctx.settings.list_objects("plugins")
    roles = []
    for rid, r in doc["roles"].items():
        cands = [{"id": o.id, "type": o.doc.get("type"), "enabled": o.enabled}
                 for o in rows if isinstance(o.doc, dict) and o.doc.get("type") in r["types"]]
        if T.is_entity(r):
            cands = [e for c in cands for e in _entities(ctx, c, r.get("class"))]
        roles.append({"role": rid, "label": r["label"], "help": r.get("help", ""), "types": list(r["types"]),
                      "kind": "entity" if T.is_entity(r) else "source", "candidates": cands})
    return {"id": doc["id"], "title": doc["title"], "description": doc.get("description", ""),
            "prefix": doc.get("prefix", doc["id"]), "roles": roles, "pages": list(doc["pages"])}


@require("admin")
async def template_list(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return web.json_response({"templates": [_describe(ctx, d) for d in T.all_templates().values()],
                              "readonly": bool(ctx.readonly)})


@require("admin")
async def template_instantiate(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    doc = T.get(request.match_info["id"])
    if doc is None:
        raise ApiError(404, "not_found", "no such template")
    body = await read_json(request)
    dry = _truthy(body.get("dry_run"))
    if not dry:
        guard_readonly(ctx)
    roles = body.get("roles", {})
    if not isinstance(roles, dict) or not all(isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in roles.items()):
        raise ApiError(400, "bad_request", 'send "roles": {"<role>": "<source id>"}')
    name = body.get("name")
    if name is not None and not isinstance(name, str):
        raise ApiError(400, "bad_request", "name is text")
    configs = {o.id: o.doc for o in ctx.settings.list_objects("plugins") if isinstance(o.doc, dict)}
    for role, sid in roles.items():
        spec = doc["roles"].get(role)
        if spec is None or not sid:
            continue
        if T.is_entity(spec):
            sid = sid.partition("/")[0]
        if configs.get(sid, {}).get("type") not in spec["types"]:
            raise ApiError(422, "invalid", f"{sid!r} is not a source of type {' or '.join(spec['types'])}", field=f"roles.{role}")
    try:
        out = T.instantiate(doc, roles, name or None, configs)
    except T.TemplateError as e:
        raise ApiError(422, "invalid", str(e), field=e.field) from None
    taken = [n for n in out["pages"] if ctx.settings.get_object("pages", n) is not None] + \
            [n for n in out["dashboards"] if ctx.settings.get_object("dashboards", n) is not None]
    if taken:
        raise ApiError(409, "exists", f"already in use: {', '.join(taken)}; choose another name", field="name")
    _import_layouts_valid(ctx, out)
    p = request[PRINCIPAL]
    try:
        rep = await asyncio.to_thread(lambda: ctx.settings.import_document(out, replace=False, actor=p.actor, dry_run=dry))
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    if not dry:
        _audit(ctx, request, "template_instantiate", f"{doc['id']}: {', '.join(out['pages'])}")
        await _changed(ctx)
    return web.json_response({"dry_run": dry, "pages": list(out["pages"]), "dashboards": list(out["dashboards"]),
                              "added": rep.added}, status=200 if dry else 201)


def add_routes(app: web.Application, prefix: str) -> None:
    r = app.router
    r.add_get(prefix + "/templates", template_list)
    r.add_post(prefix + "/templates/{id}/instantiate", template_instantiate)
