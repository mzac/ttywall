"""Read-only views of the configuration (admin): plugin types, sources, pages, settings sections, history,
audit, users, sessions, system info. Every document goes through ``redact`` and no secret value is ever read:
secrets are shown as ``secret_info`` (name, set, updated, needs_reentry).

M10 adds the write routes next to these (same URLs, other methods) and enforces ``managed_by_file``
(``locked``) and ``TTYWALL_CONFIG_READONLY`` (``ctx.readonly``) there.
"""

from __future__ import annotations

import platform
import shutil
import sys
import time
from typing import Any

from aiohttp import web

from ttywall import __version__
from ttywall.core.pagescenes import SCENE_INFO
from ttywall.plugin_api import API_VERSION, CATEGORIES
from ttywall.plugins.base import CATEGORY_HEADINGS
from ttywall.plugins.base import Plugin as _Base
from ttywall.settings.refs import missing_source_boxes
from ttywall.web.auth import PRINCIPAL, ApiError, require  # noqa: F401
from ttywall.web.context import CTX, redact, redact_urls

PAGE_LIMIT = 200


def _limit(request: web.Request, default: int = 50) -> int:
    try:
        n = int(request.query.get("limit", default))
    except ValueError:
        raise ApiError(400, "bad_request", "limit must be a number") from None
    return max(1, min(n, PAGE_LIMIT))


def missing_programs(cls) -> list[dict[str, Any]]:
    """``[{"name", "present"}]`` for the programs a plugin type declares in ``requires`` (plugin API 1.6)."""
    when = getattr(cls, "requires_when", None) or {}
    out = []
    for n in (getattr(cls, "requires", ()) or ()):
        w = when.get(n)
        cond = {"field": str(w["field"]), "pattern": str(w["pattern"])} if w and "field" in w and "pattern" in w else None
        out.append({"name": str(n), "present": shutil.which(str(n)) is not None, "when": cond})
    return out


_CATEGORY_ORDER = {key: i for i, key in enumerate(CATEGORIES)}
_CATEGORY_HEADING = {key: heading for heading, keys in CATEGORY_HEADINGS.items() for key in keys}


def plugin_type_docs(ctx) -> list[dict[str, Any]]:
    reg = ctx.plugin_registry
    out = []
    if reg is None:
        return out
    for name in reg.names():
        cls = reg.get(name)
        cat = getattr(cls, "category", "") or ""
        if cat not in CATEGORIES:
            cat = "generic"
        out.append({"type": name, "title": getattr(cls, "title", "") or name, "api": getattr(cls, "api", None),
                    "category": cat, "category_label": CATEGORIES[cat],
                    "category_heading": _CATEGORY_HEADING[cat], "category_order": _CATEGORY_ORDER[cat],
                    "summary": getattr(cls, "summary", "") or "",
                    "keywords": list(getattr(cls, "keywords", ()) or ()),
                    "page_scenes": [{"scene": s, "name": SCENE_INFO[s][0], "text": SCENE_INFO[s][1]}
                                    for s in (getattr(cls, "page_scenes", ()) or ()) if s in SCENE_INFO],
                    "requires": missing_programs(cls),
                    "external": (getattr(reg, "origins", {}) or {}).get(name, "built-in") != "built-in",
                    "config_schema": getattr(cls, "config_schema", {}),
                    "secrets": dict(getattr(cls, "secrets", {}) or {}),
                    "secrets_multiline": list(getattr(cls, "secrets_multiline", ()) or ()),
                    "context_secret": getattr(cls, "context_secret", "") or "",
                    "default_interval": getattr(cls, "default_interval", None),
                    "has_choices": getattr(cls, "choices", None) is not getattr(_Base, "choices", None),
                    "has_test": getattr(cls, "test", None) is not getattr(_Base, "test", None),
                    "widgets": sorted(getattr(cls, "widgets", {}) or {})})
    return out


def _secrets_optional(ctx, ptype: str) -> bool:
    """A type none of whose secrets is needed (``syslog``'s TLS files): nothing is listed as still to enter."""
    try:
        return bool(getattr(ctx.plugin_registry.get(ptype), "secrets_optional", False))
    except (AttributeError, KeyError):
        return False


def _hidden_for(ctx, ptype: str) -> frozenset[str]:
    reg = ctx.plugin_registry
    if reg is None:
        return frozenset()
    try:
        return frozenset(getattr(reg.get(ptype), "secrets", {}) or {})
    except KeyError:
        return frozenset()


_REFS = ("_file", "_env")


def _plain_options(doc: dict, secrets: frozenset[str]) -> tuple[dict, dict]:
    """(the editable options, the secret references): ``id``, ``type``, the secrets and every
    ``<x>_file`` / ``<x>_env`` are not options a form edits; URLs lose any credentials."""
    opts, refs = {}, {}
    for k, v in doc.items():
        if k in ("id", "type") or k in secrets:
            continue
        if k.endswith(_REFS):
            refs[k.rsplit("_", 1)[0]] = k.rsplit("_", 1)[1]
            continue
        opts[k] = redact_urls(v)
    return opts, refs


def source_docs(ctx) -> list[dict[str, Any]]:
    secrets = ctx.settings.secret_info("plugins")
    out = []
    for row in ctx.settings.list_objects("plugins"):
        doc = row.doc if isinstance(row.doc, dict) else {}
        ptype = str(doc.get("type", ""))
        v = ctx.store.view(row.id) if row.id in ctx.store.source_ids() else None
        hidden = _hidden_for(ctx, ptype)
        opts, refs = _plain_options(doc, hidden)
        stored = {s["name"] for s in secrets if s["owner"] == row.id}
        out.append({
            "id": row.id, "type": ptype, "enabled": row.enabled, "origin": row.origin, "locked": row.locked,
            "locked_reason": "managed by the configuration file" if row.locked else None,
            "config": redact(doc, hidden),
            "options": opts, "secret_refs": refs,
            # once one secret is there the others are optional or alternatives (token vs pasted kubeconfig)
            "secrets_missing": [] if _secrets_optional(ctx, ptype) or (stored & set(hidden)) or (set(refs) & set(hidden)) else
                               sorted(n for n in hidden if n not in stored and n not in refs),
            "secrets": [{k: s[k] for k in ("name", "set", "updated", "needs_reentry")}
                        for s in secrets if s["owner"] == row.id],
            "state": v.status.state.value if v else None,
            "last_ok": v.status.last_ok if v else None,
            "last_error": v.status.last_error if v else None,
            "age": v.age if v else None,
            "items": len(v.items) if v else None,
            "builtin": False,
        })
    return out


def builtin_source_doc(ctx) -> dict[str, Any] | None:
    """#461: the implicit ``self`` source (read-only, not stored) as a row for the Sources page, or None when it does not
    run (turned off on the Sources page, or an enabled stored ``self`` source/id exists). Read from the settings
    store, as the running configuration (and with it the scheduler) follows a write only within 2 s."""
    from ttywall.config import BUILTIN_SELF, builtin_self_wanted
    general = (ctx.settings.get_section("general") or (None, None))[0]
    rows = ctx.settings.list_objects("plugins")
    if not builtin_self_wanted(general if isinstance(general, dict) else None,
                               [r.doc for r in rows if r.enabled and isinstance(r.doc, dict)]):
        return None
    v = ctx.store.view("self") if "self" in ctx.store.source_ids() else None
    return {"id": "self", "type": "self", "state": v.status.state.value if v else None,
            "last_error": v.status.last_error if v else None, "age": v.age if v else None,
            "last_ok": v.status.last_ok if v else None,
            "items": len(v.items) if v else None, "config": dict(BUILTIN_SELF),
            # a disabled stored source with the id ``self``: the built-in one runs, but the id is taken
            "id_taken": any(r.id == "self" for r in rows)}


@require("admin")
async def plugin_types(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    refused = dict(getattr(ctx.plugin_registry, "refused", {}) or {})
    return web.json_response({"types": plugin_type_docs(ctx), "refused": refused})


def builtin_api_doc(ctx) -> dict[str, Any] | None:
    """#474: the built-in ``self`` source in the shape of a ``GET /plugins`` row (origin ``builtin``, locked, no
    secrets); None when it does not run. Not stored, so exports and backups do not carry it."""
    b = builtin_source_doc(ctx)
    if b is None:
        return None
    return {"id": "self", "type": "self", "enabled": True, "origin": "builtin", "locked": True,
            "locked_reason": "built-in source (turn it off on the Sources page, or store a self source)",
            "config": b["config"], "options": {k: v for k, v in b["config"].items() if k not in ("id", "type")}, "secret_refs": {}, "secrets_missing": [],
            "secrets": [], "state": b["state"], "last_ok": b["last_ok"], "last_error": b["last_error"], "age": b["age"],
            "items": b["items"], "builtin": True, "id_taken": b["id_taken"]}


@require("admin")
async def plugins(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    rows = source_docs(ctx)
    b = builtin_api_doc(ctx)
    return web.json_response({"plugins": ([b] if b else []) + rows})


@require("admin")
async def plugin_one(request: web.Request) -> web.Response:
    for d in source_docs(request.app[CTX]):
        if d["id"] == request.match_info["id"]:
            return web.json_response(d)
    raise ApiError(404, "not_found", "no such source")


def page_docs(ctx) -> list[dict[str, Any]]:
    from ttywall.web.api_layout import page_usage
    use = page_usage(ctx)  # issue #220: [] = the page is not used anywhere
    return [{"id": r.id, "origin": r.origin, "locked": r.locked, "enabled": r.enabled, "page": redact(r.doc),
             "used_by": use.get(r.id, [])}
            for r in ctx.settings.list_objects("pages")]


@require("admin")
async def pages(request: web.Request) -> web.Response:
    return web.json_response({"pages": page_docs(request.app[CTX])})


@require("admin")
async def settings_section(request: web.Request) -> web.Response:
    ctx, name = request.app[CTX], request.match_info["section"]
    got = ctx.settings.get_section(name)
    if got is None:
        raise ApiError(404, "not_found", "no such settings section, or nothing stored for it")
    doc, origin = got
    return web.json_response({"section": name, "origin": origin, "locked": origin == "file", "settings": redact(doc)})


@require("admin")
async def history(request: web.Request) -> web.Response:
    return web.json_response({"history": request.app[CTX].settings.history(_limit(request, 20))})


@require("admin")
async def audit(request: web.Request) -> web.Response:
    rows = request.app[CTX].settings.db.query(
        "SELECT at, actor, action, target, address FROM audit ORDER BY id DESC LIMIT ?", (_limit(request, 100),))
    return web.json_response({"audit": [dict(r) for r in rows]})


@require("admin")
async def users(request: web.Request) -> web.Response:
    rows = request.app[CTX].settings.db.query(
        "SELECT id, name, role, must_change, disabled, created, last_login FROM users ORDER BY name")
    return web.json_response({"users": [
        {"id": r["id"], "name": r["name"], "role": r["role"], "must_change": bool(r["must_change"]),
         "disabled": bool(r["disabled"]), "created": r["created"], "last_login": r["last_login"]} for r in rows]})


@require("admin")
async def sessions(request: web.Request) -> web.Response:
    ctx, me = request.app[CTX], request[PRINCIPAL]
    rows = ctx.settings.db.query(
        "SELECT s.id_hash, s.created, s.expires, s.address, u.name, u.id AS uid FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.expires > ? ORDER BY s.created DESC", (ctx.auth.clock(),))
    return web.json_response({"sessions": [
        {"id": r["id_hash"][:12], "user": r["name"], "user_id": r["uid"], "created": r["created"], "expires": r["expires"],
         "address": r["address"], "current": r["id_hash"] == me.session_hash} for r in rows]})


_USAGE_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}


def data_usage(path: str | None) -> dict[str, Any] | None:
    """Bytes under the data directory (files only, by top-level name) and the free space of its volume.

    Cached for 30 s: the walk is blocking and About/system info may be reloaded often."""
    if not path:
        return None
    import time

    hit = _USAGE_CACHE.get(path)
    if hit and time.monotonic() - hit[0] < 30:
        return hit[1]
    res = _data_usage(path)
    _USAGE_CACHE[path] = (time.monotonic(), res)
    return res


def _data_usage(path: str) -> dict[str, Any] | None:
    import os
    import shutil

    parts: dict[str, int] = {}
    try:
        with os.scandir(path) as it:
            for e in it:
                size = 0
                try:
                    if e.is_dir(follow_symlinks=False):
                        for root, _d, files in os.walk(e.path):
                            for f in files:
                                try:
                                    size += os.lstat(os.path.join(root, f)).st_size
                                except OSError:
                                    pass
                    else:
                        size = e.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                parts[e.name] = size
        free = shutil.disk_usage(path).free
    except OSError:
        return None
    return {"total": sum(parts.values()), "free": free, "parts": dict(sorted(parts.items(), key=lambda kv: -kv[1])[:10])}


def tls_next_doc(ctx) -> dict[str, Any] | None:
    """The staged certificate (3.7) and the displays it was announced to; None when nothing is staged."""
    from ttywall.web import tls as T
    nxt = T.staged(ctx.data_dir)
    if nxt is None:
        return None
    hub = ctx.hub
    told = sorted(hub.announced_to) if hub is not None and hub.announced_pin == nxt.pin else []
    sure = sorted(d for d, pins in getattr(hub, "pins_seen", {}).items() if nxt.pin in pins) if hub is not None else []
    return {"fingerprint_sha256": nxt.fingerprint, "pin": nxt.pin, "self_signed": nxt.self_signed,
            "not_after": T.not_after(nxt.cert_file),
            "announced_to": told, "confirmed_by": sure,
            "connected": sorted(hub.sessions) if hub is not None else []}


def tls_expiry(ctx) -> dict[str, Any] | None:
    """When the certificate the displays are served expires: {"not_after": epoch, "days": whole days left (negative
    once expired)}; None without TLS or when the file cannot be read."""
    from ttywall.web import tls as T
    if ctx.tls is None:
        return None
    t = T.not_after(ctx.tls.cert_file)
    return None if t is None else {"not_after": t, "days": int((t - time.time()) // 86400)}


def tls_info(ctx) -> dict[str, Any] | None:
    """The certificate the displays are served; None without TLS."""
    if ctx.tls is None:
        return None
    return {"fingerprint_sha256": ctx.tls.fingerprint, "pin": ctx.tls.pin, "self_signed": ctx.tls.self_signed}


def system_doc(ctx) -> dict[str, Any]:
    cfg = ctx.config_getter()
    reg = ctx.plugin_registry
    box = getattr(ctx.settings, "box", None)
    return {
        "version": __version__, "plugin_api": f"{API_VERSION[0]}.{API_VERSION[1]}", "python": platform.python_version(),
        "platform": sys.platform, "revision": ctx.settings.revision, "started": ctx.started,
        "uptime": time.time() - ctx.started, "config_readonly": ctx.readonly,
        "listeners": {"ssh_viewer": f"{cfg.ssh_host}:{cfg.ssh_port}" if cfg.ssh_enabled else "off",
                      "http": f"{cfg.http_host}:{cfg.http_port}",
                      "https": f"{cfg.https_host}:{cfg.https_port}" if ctx.tls is not None and cfg.https_port else "off",
                      **ctx.listeners},
        "tls": tls_info(ctx),
        "tls_next": tls_next_doc(ctx),
        "tls_expiry": tls_expiry(ctx),
        "plugins": {"loaded": reg.names() if reg else [], "refused": dict(getattr(reg, "refused", {}) or {}),
                    "origins": dict(getattr(reg, "origins", {}) or {})},
        "data_usage": data_usage(ctx.data_dir),
        "secret_key": {"source": getattr(box, "source", None), "id": getattr(box, "key_id", None)},
        "data_dir_configured": bool(getattr(ctx.settings.process, "data_dir", None)),
        "missing_sources": [{k: m[k] for k in ("id", "box", "box_index", "widget", "source", "link")}
                            for m in missing_source_boxes(ctx.settings)],
    }


@require("admin")
async def system_info(request: web.Request) -> web.Response:
    return web.json_response(system_doc(request.app[CTX]))


@require("admin")
async def system_log(request: web.Request) -> web.Response:
    """The last 200 log lines, redacted when they were written."""
    from ttywall import logtail

    return web.json_response({"lines": logtail.tail(logtail.LINES)})


def add_routes(app: web.Application, prefix: str) -> None:
    g = app.router.add_get
    g(prefix + "/plugin-types", plugin_types)
    g(prefix + "/plugins", plugins)
    g(prefix + "/plugins/{id}", plugin_one)
    g(prefix + "/pages", pages)
    g(prefix + "/settings/{section}", settings_section)
    g(prefix + "/config/history", history)
    g(prefix + "/audit", audit)
    g(prefix + "/users", users)
    g(prefix + "/sessions", sessions)
    g(prefix + "/system/info", system_info)
    g(prefix + "/system/log", system_log)
