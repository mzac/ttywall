"""Dashboards, pages, themes, schedules and display layout settings (M11, docs/architecture.md 13 and 17).

The same rules as ``web/api_write`` apply: every write goes through the settings store (validated, one
transaction, history), ``TTYWALL_CONFIG_READONLY`` and objects of origin ``file`` answer 409 ``managed_by_file``,
errors of invalid input are 422 ``invalid``. The body of ``PUT /dashboards/{id}``, ``/pages/{id}``, ``/themes/{id}``
and ``/schedules/{id}`` is the object's document itself, in the bootstrap file's shape.

Previews are rendered by the server with the real renderer (``render.layout.render_page``) against the live
store, as rows of styled text runs plus the theme's 16 colours: what a display of that size would show.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Mapping
from typing import Any

from aiohttp import web

from ttywall.config import ConfigError, plugins_with_builtin
from ttywall.core.screensaver import page_of
from ttywall.core import pagelayout as PL
from ttywall.core.dashboards import FONT_NAME, font_cell, grid_for_font
from ttywall.render import fontpreview as FP
from ttywall.render import themes as T
from ttywall.render.qrwidget import SECRET_NAME_RE as QR_SECRET_NAME
from ttywall.render.cells import Grid
from ttywall.render.info import HeaderInfo
from ttywall.render.term import LINUX
from ttywall.settings.store import LockedError
from ttywall.web.api_write import _audit, _changed, _fail, grid_runs, guard_locked, guard_readonly
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX
from ttywall.web.pending import PENDING, PendingSecrets

log = logging.getLogger("ttywall.web")

OBJ_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
PREVIEW_MIN, PREVIEW_MAX_COLS, PREVIEW_MAX_ROWS = (20, 6), 500, 200
KINDS = {"dashboards": "dashboard", "pages": "page", "themes": "theme", "schedules": "schedule"}


# ---- generic object routes -----------------------------------------------------------------------


def _key_pages(keys: Any) -> list[tuple[str, str]]:
    """(key, page) of the custom keys (#155) that go to a page: ``r: name`` or ``r: {page: name}``."""
    out = []
    for key, raw in (keys.items() if isinstance(keys, dict) else ()):
        page = raw if isinstance(raw, str) else raw.get("page") if isinstance(raw, dict) and len(raw) == 1 else None
        if isinstance(page, str) and page:
            out.append((str(key), page))
    return out


def page_usage(ctx) -> dict[str, list[dict[str, str]]]:
    """Where each page is used (issue #220), computed from the stored config, never stored:
    ``{page: [{"kind": dashboard|display|key|schedule|webhook|wall, "id": ..., "detail": ...}]}``. A display counts through
    the pages it can show (``Config.page_names_for``: its dashboard, else its own list; a display with neither
    shows every page and is not counted, so it cannot hide pages used nowhere else), a custom key through
    ``keys:`` on a dashboard or ``displays.<id>.keyboard.keys``, a schedule through ``set.page``, a screensaver
    through its ``page:<name>`` style. Disabled
    objects count too (re-enabling them needs the page); their detail says so. Pages that do not exist are
    left in (the caller only looks up its own)."""
    out: dict[str, list[dict[str, str]]] = {}
    seen: set[tuple[str, str, str, str]] = set()

    def add(page: Any, kind: str, oid: str, detail: str, enabled: bool) -> None:
        detail = detail + (" (disabled)" if not enabled else "")
        if isinstance(page, str) and page and (page, kind, oid, detail) not in seen:
            seen.add((page, kind, oid, detail))
            out.setdefault(page, []).append({"kind": kind, "id": oid, "detail": detail})

    dashes = {o.id: o for o in ctx.settings.list_objects("dashboards") if isinstance(o.doc, dict)}
    for did, o in dashes.items():
        for p in o.doc.get("pages") or []:
            add(p, "dashboard", did, f"dashboard {did}", o.enabled)
        for key, p in _key_pages(o.doc.get("keys")):
            add(p, "key", did, f"key {key} on dashboard {did}", o.enabled)
    for did, o in dashes.items():
        add(page_of(o.doc.get("screensaver")), "dashboard", did, f"screensaver of dashboard {did}", o.enabled)
    for o in ctx.settings.list_objects("display_configs"):
        sv = o.doc.get("screensaver") if isinstance(o.doc, dict) else None
        if isinstance(sv, dict):
            for style in [sv.get("style"), *(sv.get("playlist") or [])]:
                add(page_of(style), "display", o.id, f"screensaver of display {o.id}", o.enabled)
    for o in ctx.settings.list_objects("display_configs"):
        d = o.doc if isinstance(o.doc, dict) else {}
        dash = dashes.get(d.get("dashboard")) if isinstance(d.get("dashboard"), str) else None
        if dash is not None:
            for p in dash.doc.get("pages") or []:
                add(p, "display", o.id, f"display {o.id} (dashboard {dash.id})", o.enabled)
        else:
            for p in d.get("pages") or []:
                add(p, "display", o.id, f"display {o.id}", o.enabled)
        kb = d.get("keyboard") if isinstance(d.get("keyboard"), dict) else {}
        for key, p in _key_pages(kb.get("keys")):
            add(p, "key", o.id, f"key {key} on display {o.id}", o.enabled)
    for o in ctx.settings.list_objects("schedules"):
        st = o.doc.get("set") if isinstance(o.doc, dict) else None
        add(st.get("page") if isinstance(st, dict) else None, "schedule", o.id, f"schedule {o.id}", o.enabled)
        add(page_of(st.get("screensaver")) if isinstance(st, dict) else None, "schedule", o.id,
            f"screensaver of schedule {o.id}", o.enabled)
    for o in ctx.settings.list_objects("webhooks"):  # rules that show the page (#525)
        for r in (o.doc.get("rules") or []) if isinstance(o.doc, dict) else []:
            do = r.get("do") if isinstance(r, dict) else None
            if isinstance(do, dict):
                add(do.get("page"), "webhook", o.id, f"webhook {o.id}", o.enabled)
    walls = ctx.settings.get_section("walls")  # a wall with a fixed page (#134)
    for wid, w in ((walls[0] if walls and isinstance(walls[0], dict) else {}) or {}).items():
        if isinstance(w, dict):
            add(w.get("page"), "wall", wid, f"wall {wid}", w.get("enabled", True) is not False)
    return out


def object_docs(ctx, kind: str) -> list[dict[str, Any]]:
    rows = [{"id": o.id, "origin": o.origin, "locked": o.locked, "doc": o.doc} for o in ctx.settings.list_objects(kind)]
    if kind == "pages":  # issue #220: where each page is used; [] = not used anywhere
        use = page_usage(ctx)
        for r in rows:
            r["used_by"] = use.get(r["id"], [])
    return rows


def _known_pages(ctx) -> dict[str, Any]:
    """Stored pages and the ones the bootstrap file declares: the places a qr box's password reference may come from."""
    known = dict(ctx.config_getter().pages)
    known.update({o.id: o.doc for o in ctx.settings.list_objects("pages")})
    return known


def _pending(request: web.Request) -> PendingSecrets:
    return request.app[PENDING]


def _pending_owner(request: web.Request) -> str:
    pr = request[PRINCIPAL]
    return pr.session_hash or f"{pr.kind}:{pr.name}"


def _owned(ctx, request: web.Request | None = None):
    """The password names a page may reference: stored under it, or (the editor's own session) pending for its first save."""
    def names(page: str) -> list[str]:
        out = [n for n, _ in ctx.settings.secret_names("pages", page)]
        if request is not None:
            out += _pending(request).names(_pending_owner(request), page)
        return out
    return names


SECRET_NAME = re.compile(QR_SECRET_NAME)
MAX_PAGE_SECRET = 200


def _qr_secret_target(request: web.Request):
    ctx = request.app[CTX]
    guard_readonly(ctx)
    pid, name = request.match_info["id"], request.match_info["name"]
    cur = ctx.settings.get_object("pages", pid)
    if cur is None:
        if not OBJ_ID.match(pid) or pid in ctx.config_getter().pages:
            raise ApiError(404, "not_found", "no such page")
    else:
        guard_locked(f"page {pid!r}", cur.origin)
    if not SECRET_NAME.match(name):
        raise ApiError(404, "not_found", "not a page secret name")
    return ctx, pid, name, cur is not None


@require("admin")
async def page_secret_put(request: web.Request) -> web.Response:
    """``{"value": "..."}``: store the write-only Wi-Fi password of a ``qr`` box of a stored page under ``name`` (the
    box names it with ``password_secret``). The value is never returned."""
    ctx, pid, name, stored = _qr_secret_target(request)
    value = (await read_json(request)).get("value")
    if not isinstance(value, str) or not value or len(value) > MAX_PAGE_SECRET:
        raise ApiError(422, "invalid", f"value must be non-empty text of at most {MAX_PAGE_SECRET} characters")
    if not stored:  # a page not saved yet: kept in memory for this session until the first save
        if not _pending(request).put(_pending_owner(request), pid, name, value):
            raise ApiError(429, "too_many", "too many unsaved passwords: save the page or wait")
        return web.json_response({"stored": True, "pending": True})
    try:
        ctx.settings.set_secret("pages", pid, name, value, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "secret_set", f"pages/{pid}/{name}")
    ctx.store._bump()  # the screens draw the new code now
    await _changed(ctx)
    return web.json_response({"stored": True})


@require("admin")
async def page_secret_delete(request: web.Request) -> web.Response:
    ctx, pid, name, stored = _qr_secret_target(request)
    if not stored:
        _pending(request).drop(_pending_owner(request), pid, name)
        return web.json_response({"stored": False})
    try:
        ctx.settings.delete_secret("pages", pid, name, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "secret_delete", f"pages/{pid}/{name}")
    ctx.store._bump()
    await _changed(ctx)
    return web.json_response({"stored": False})


@require("admin")
async def page_secrets_move(request: web.Request) -> web.Response:
    """``{"to": "<new id>"}``: the editor's page, not saved yet, got another name: its pending passwords follow."""
    ctx = request.app[CTX]
    guard_readonly(ctx)
    old = request.match_info["id"]
    to = (await read_json(request)).get("to")
    if not isinstance(to, str) or not OBJ_ID.match(to) or not OBJ_ID.match(old):
        raise ApiError(422, "invalid", "to: a page id")
    if ctx.settings.get_object("pages", to) is not None or to in ctx.config_getter().pages:
        raise ApiError(409, "exists", "a page with that name exists")
    n = _pending(request).move(_pending_owner(request), old, to)
    return web.json_response({"moved": n})


def _adopt_pending(ctx, request: web.Request, pid: str, doc: Any) -> None:
    """The first save of a page: the passwords typed before it move under the page (encrypted in the settings store)."""
    pend = _pending(request)
    owner = _pending_owner(request)
    if not pend.names(owner, pid):
        return
    want: set[str] = set()
    for b in (doc.get("boxes") if isinstance(doc, dict) else None) or []:
        o = b.get("options") if isinstance(b, dict) else None
        if isinstance(o, dict) and isinstance(o.get("password_secret"), str):
            want.add(o["password_secret"])
    for name, value in pend.take(owner, pid, want).items():
        ctx.settings.set_secret("pages", pid, name, value, actor=request[PRINCIPAL].actor)
    ctx.store._bump()


def _box_field(msg: str) -> str | None:
    """The box a layout message names ("box 3 (clock): ...", "page 'p', box 3 (qr): ..."), as ``boxes.<n from 0>``."""
    m = re.search(r"\bbox (\d+)\b", msg)
    return f"boxes.{int(m.group(1)) - 1}" if m else ("boxes" if msg.startswith("boxes") else None)


def _put(kind: str):
    label = KINDS[kind]

    @require("admin")
    async def handler(request: web.Request) -> web.Response:
        ctx = request.app[CTX]
        guard_readonly(ctx)
        oid = request.match_info["id"]
        if not OBJ_ID.match(oid):
            raise ApiError(422, "invalid", "id: letters, digits, '-', '_' and '.' (at most 40, starting with a letter or digit)")
        cur = ctx.settings.get_object(kind, oid)
        guard_locked(f"{label} {oid!r}", cur.origin if cur else None)
        doc = await read_json(request)
        if kind == "pages" and isinstance(doc, dict):
            bad = PL.problems(doc, limit=True)
            if bad:
                raise ApiError(422, "invalid", "; ".join(bad)[:400], field=_box_field(bad[0]))
            from ttywall.render.templatewidget import page_syntax_errors

            tbad = page_syntax_errors(doc)
            if tbad:
                raise ApiError(422, "invalid", "; ".join(m for _, m in tbad)[:400], field=f"boxes.{tbad[0][0]}.options.text")
            from ttywall.render.qrwidget import web_ref_errors  # password_file/_env are for the bootstrap file

            bad = web_ref_errors({oid: doc}, _known_pages(ctx), _owned(ctx, request))
            if bad:
                raise ApiError(422, "invalid", "; ".join(bad)[:400], field=_box_field(bad[0]))
        if kind == "themes" and isinstance(doc, dict):
            try:  # stored the same way however it was typed (#AABBCC, aabbcc)
                doc = {**doc, "palette": list(T.normalise_palette(doc.get("palette")))}
            except T.ThemeError:
                pass  # the store's own check reports it
        try:
            ctx.settings.put_object(kind, oid, doc, actor=request[PRINCIPAL].actor)
        except (ConfigError, LockedError, KeyError) as e:
            raise _fail(e, prefix=(kind, oid)) from None
        if kind == "pages":
            _adopt_pending(ctx, request, oid, doc)
            ctx.settings.prune_page_secrets(oid, doc, actor=request[PRINCIPAL].actor)  # a removed box takes its password
        _audit(ctx, request, f"{label}_{'edit' if cur else 'add'}", oid)
        await _changed(ctx)
        o = ctx.settings.get_object(kind, oid)
        return web.json_response({"id": oid, "origin": o.origin, "locked": o.locked, "doc": o.doc}, status=200 if cur else 201)

    return handler


def _delete(kind: str):
    label = KINDS[kind]

    @require("admin")
    async def handler(request: web.Request) -> web.Response:
        ctx = request.app[CTX]
        guard_readonly(ctx)
        oid = request.match_info["id"]
        cur = ctx.settings.get_object(kind, oid)
        if cur is None:
            raise ApiError(404, "not_found", f"no such {label}")
        guard_locked(f"{label} {oid!r}", cur.origin)
        try:
            ctx.settings.delete_object(kind, oid, actor=request[PRINCIPAL].actor)
        except (ConfigError, LockedError, KeyError) as e:
            raise _fail(e) from None
        _audit(ctx, request, f"{label}_delete", oid)
        await _changed(ctx)
        return web.json_response({"deleted": oid})

    return handler


@require("admin")
async def pages_delete(request: web.Request) -> web.Response:
    """``{"ids": [...]}``: delete pages used nowhere as ONE change in the history (issue #299). Each page is checked
    again at delete time: one that is used since, is managed by the configuration file or does not exist is left
    alone and named in ``skipped`` with the reason; the others go. ``{"deleted": [...], "skipped": {id: reason}}``."""
    ctx = request.app[CTX]
    guard_readonly(ctx)
    body = await read_json(request)
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids) or len(ids) > 500:
        raise ApiError(422, "invalid", "ids: a list of one to 500 page names")
    use: dict[str, list[dict[str, str]]] = {}

    def keep(pid: str) -> str | None:
        if not use:
            use.update(page_usage(ctx))
        refs = use.get(pid)
        if refs:
            return "used by " + ", ".join(r["detail"] for r in refs)
        for o in ctx.settings.list_objects("display_configs"):  # a list a display keeps but does not show (it has a dashboard)
            if isinstance(o.doc, dict) and pid in (o.doc.get("pages") or []):
                return f"still in the page list of display {o.id}"
        return None

    try:
        deleted, skipped = ctx.settings.delete_pages(ids, keep, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    if deleted:
        _audit(ctx, request, "page_delete", ", ".join(deleted))
        await _changed(ctx)
    return web.json_response({"deleted": deleted, "skipped": skipped})


@require("admin")
async def page_rename(request: web.Request) -> web.Response:
    """``{"to": "<new name>"}``: rename a page and every dashboard, display assignment and schedule that names it."""
    ctx = request.app[CTX]
    guard_readonly(ctx)
    old = request.match_info["id"]
    body = await read_json(request)
    new = body.get("to") if isinstance(body, dict) else None
    if not isinstance(new, str) or not OBJ_ID.match(new):
        raise ApiError(422, "invalid", "to: letters, digits, '-', '_' and '.' (at most 40, starting with a letter or digit)")
    cur = ctx.settings.get_object("pages", old)
    if cur is None:
        raise ApiError(404, "not_found", "no such page")
    guard_locked(f"page {old!r}", cur.origin)
    if new == old:
        return web.json_response({"id": old, "updated": []})
    if ctx.settings.get_object("pages", new) is not None:
        raise ApiError(409, "exists", f"a page named {new!r} exists already")
    try:
        refs = ctx.settings.rename_page(old, new, actor=request[PRINCIPAL].actor)
    except LockedError as e:
        raise ApiError(409, "managed_by_file", str(e)) from None
    except (ConfigError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "page_rename", f"{old} -> {new}")
    await _changed(ctx)
    return web.json_response({"id": new, "updated": refs})


def _list(kind: str):
    @require("admin")
    async def handler(request: web.Request) -> web.Response:
        return web.json_response({kind: object_docs(request.app[CTX], kind)})

    return handler


def theme_docs(ctx) -> list[dict[str, Any]]:
    out = [{"id": t.id, "title": t.title, "builtin": True, "locked": True, "origin": "builtin", "doc": t.doc()}
           for t in T.BUILTIN.values()]
    for o in ctx.settings.list_objects("themes"):
        d = dict(o.doc)
        out.append({"id": o.id, "title": d.get("title") or o.id, "builtin": False, "locked": o.locked,
                    "origin": o.origin, "doc": d})
    return out


@require("admin")
async def themes_list(request: web.Request) -> web.Response:
    return web.json_response({"themes": theme_docs(request.app[CTX]), "roles": {k: list(v) for k, v in T.ROLE_SLOTS.items()},
                              "lines": list(T.LINE_STYLES)})


# ---- widgets the page editor offers --------------------------------------------------------------


def _pair(v: Any) -> tuple[int, int] | None:
    if (isinstance(v, (tuple, list)) and len(v) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 10000 for n in v)):
        return int(v[0]), int(v[1])
    return None


def _hints_of(factory: Any) -> PL.Spec | None:
    """The widget's ``size_hints`` as a :class:`PL.Spec`; None (the fallback table applies) when it declares none or
    something that is not a SizeHints-like value (a third-party widget must not break the editor)."""
    h = getattr(factory, "size_hints", None)
    mn, pf = _pair(getattr(h, "min", None)), _pair(getattr(h, "preferred", None))
    mx, grow = getattr(h, "max", None), getattr(h, "grow", "both")
    if mn is None or pf is None or (mx is not None and _pair(mx) is None) or grow not in ("both", "width", "height", "none"):
        return None
    return PL.Spec(mn, pf, _pair(mx) if mx is not None else None, grow)


def widget_hints(ctx) -> dict[str, PL.Spec]:
    """``{"<source>.<widget>": Spec}`` for every configured source widget that declares ``size_hints``
    (``pagelayout._SIZES`` is the fallback for the rest and for the built-in ``problems`` box)."""
    out: dict[str, PL.Spec] = {}
    reg = ctx.plugin_registry
    for p in plugins_with_builtin(ctx.config_getter()):  # #445: the built-in self source too
        try:
            cls = reg.get(p.type) if reg is not None else None
        except KeyError:
            cls = None
        for w, factory in sorted((getattr(cls, "widgets", {}) or {}).items()):
            spec = _hints_of(factory)
            if spec is not None:
                out[f"{p.id}.{w}"] = spec
    return out


def content_sizes(ctx, doc: dict[str, Any], ref: tuple[int, int] | None) -> dict[int, tuple[int, int]]:
    """Issue #280: ``{box index: (w, h)}`` in characters for every box whose widget defines
    ``preferred_size(view, cols_available)``, asked with the live view of its source. A widget that is missing, raises
    or answers something else is left out (its declared preferred size applies)."""
    out: dict[int, tuple[int, int]] = {}
    store = getattr(ctx, "store", None)
    boxes = doc.get("boxes")
    if store is None or not isinstance(boxes, list):
        return out
    cols = ref[0] if ref else PL.REF_COLS
    for i, b in enumerate(boxes):
        if not isinstance(b, dict) or not isinstance(b.get("widget"), str):
            continue
        pid, _, wname = b["widget"].partition(".")
        try:
            if not wname or pid not in store.source_ids():
                continue
            factory = store.widget_factories(pid).get(wname)
            opts = b.get("options")
            widget = factory(opts if isinstance(opts, dict) else {}) if factory is not None else None
            fn = getattr(widget, "preferred_size", None)
            got = _pair(fn(store.view(pid), cols)) if callable(fn) else None
        except Exception:
            continue
        if got is not None:
            out[i] = got
    return out


def widget_docs(ctx) -> list[dict[str, Any]]:
    """Every ``<source>.<widget>`` the configured sources provide, plus the built-in ``problems``."""
    hints = widget_hints(ctx)
    from ttywall.core.pageoptions import core_schema

    out: list[dict[str, Any]] = [{"widget": "problems", "source": None, "title": "Problems (all sources)",
                                  **PL.size_chars("problems")},
                                 {"widget": "value", "source": None, "title": "Big value (any source)",
                                  **PL.size_chars("value")},
                                 {"widget": "machines", "source": None, "title": "Machines (free, in use, out of order)",
                                  **PL.size_chars("machines")},
                                 {"widget": "messages", "source": None, "title": "Messages (the message board)",
                                  **PL.size_chars("messages")},
                                 {"widget": "note", "source": None, "title": "Note (static text)",
                                  **PL.size_chars("note")},
                                 {"widget": "template", "source": None, "title": "Template (text with values from sources)",
                                  **PL.size_chars("template")},
                                 {"widget": "strip", "source": None, "title": "Status strip (one cell per source)",
                                  **PL.size_chars("strip")},
                                 {"widget": "timeline", "source": None, "title": "Timeline (incidents per source, uptime)",
                                  **PL.size_chars("timeline")},
                                 {"widget": "sla", "source": None, "title": "SLA (uptime per source against a target)",
                                  **PL.size_chars("sla")},
                                 {"widget": "backups", "source": None, "title": "Backups (newest good backup per job)",
                                  **PL.size_chars("backups")},
                                 *({"widget": k, "source": None, "title": t, **PL.size_chars(k)} for k, t in (
                                     ("wind", "Wind compass (speed, gust, direction)"),
                                     ("trend", "Pressure or rain trend"),
                                     ("suntimes", "Sunrise, sunset and daylight"),
                                     ("forecast", "Forecast strip"),
                                     ("history", "History graph (rows over 24 h)"),
                                     ("wind_compass", "Wind compass (pixels: speed ring, arrow, spread)"),
                                     ("thermometer", "Thermometer (temperature, feels like, high/low)"),
                                     ("wind_sock", "Windsock (speed, direction, gusts)"),
                                     ("barometer", "Barometer dial (pressure, 3 h trend)"),
                                     ("humidity", "Humidity dial (comfort band, dew point)"),
                                     ("rain_gauge", "Rain gauge (today, rate, hourly)"),
                                     ("uv_meter", "UV meter (index and risk)"),
                                     ("anemometer", "Anemometer (spinning cups, Beaufort)"),
                                     ("wind_rose", "Wind rose (directions and speeds, last 10 min)"),
                                     ("wind_trace", "Wind direction trace (direction over time)"),
                                     ("lightning", "Lightning (distance rings, strikes)"),
                                     ("sun_arc", "Sun arc (sunrise to sunset, moon)"),
                                     ("forecast_strip", "Forecast strip (icons, high/low, rain chance)"),
                                     ("light_gauge", "Light gauge (daylight, solar radiation)"),
                                     ("sky_strip", "Sky strip (cloud cover, visibility)"),
                                     ("precip", "Precipitation (type, rate, rain starting)"),
                                     ("today", "Today at a glance (high/low, rain, sun)"),
                                     ("comfort", "Comfort chart (temperature against humidity, dew point)"),
                                     ("air_quality", "Air quality and pollen"))),
                                 {"widget": "qr", "source": None, "title": "QR code (Wi-Fi, link, text, contact)",
                                  **PL.size_chars("qr")}]
    for entry in out:  # the core widgets' option schemas (#72); a source widget's own comes from its class below
        schema = core_schema(entry["widget"])
        if schema is not None:
            entry["options_schema"] = schema
    reg = ctx.plugin_registry
    for p in plugins_with_builtin(ctx.config_getter()):  # #445: the built-in self source too
        cls = None
        try:
            cls = reg.get(p.type) if reg is not None else None
        except KeyError:
            cls = None
        for w, factory in sorted((getattr(cls, "widgets", {}) or {}).items()):
            out.append({"widget": f"{p.id}.{w}", "source": p.id, "title": f"{p.id} {w}",
                        **PL.size_chars(f"{p.id}.{w}", hints)})
            doc = " ".join((getattr(factory, "__doc__", "") or "").split())
            if doc:  # the widget help in the page editor (#560): the first sentence of what the widget says about itself
                out[-1]["about"] = doc.split(". ")[0][:240]
            schema = getattr(factory, "options_schema", None)
            if isinstance(schema, Mapping):
                out[-1]["options_schema"] = schema
    return out


@require("read")   # names, titles and sizes only: what an agent with a read token needs to design pages (docs/ai-agents.md)
async def widgets_list(request: web.Request) -> web.Response:
    return web.json_response({"widgets": widget_docs(request.app[CTX])})


# ---- previews --------------------------------------------------------------------------------------


class _PreviewStore:
    """The live store, but with the page under edit in place of the configured pages."""

    def __init__(self, store: Any, pages: dict[str, Any]) -> None:
        self._store = store
        self.pages = pages

    def __getattr__(self, name: str):
        return getattr(self._store, name)


def _size(body: dict[str, Any], ctx) -> tuple[int, int]:
    did = body.get("display")
    cols, rows = body.get("cols", 240), body.get("rows", 67)
    if did is not None:  # a display's real size: the live one, else the one it last reported
        v = ctx.registry.get(str(did)) if ctx.registry is not None else None
        row = ctx.displays.get(str(did))
        if v is not None:
            cols, rows = v.cols, v.rows
        elif row is not None and "cols" in row.hello:
            cols, rows = row.hello["cols"], row.hello["rows"]
        else:
            raise ApiError(404, "not_found", "that display has not reported a size yet")
    if isinstance(cols, bool) or isinstance(rows, bool) or not isinstance(cols, int) or not isinstance(rows, int) \
            or not PREVIEW_MIN[0] <= cols <= PREVIEW_MAX_COLS or not PREVIEW_MIN[1] <= rows <= PREVIEW_MAX_ROWS:
        raise ApiError(422, "invalid", f"size: cols {PREVIEW_MIN[0]}-{PREVIEW_MAX_COLS}, rows {PREVIEW_MIN[1]}-{PREVIEW_MAX_ROWS}")
    return cols, rows


def render_preview(ctx, page_doc: dict[str, Any], cols: int, rows: int, theme: T.Theme, *, name: str = "preview",
                   identify: str | None = None, page_index: int = 0, page_count: int = 1,
                   rotating: bool = False, page_name: str = "preview", banner: tuple = (),
                   messages: tuple | None = None, header: Mapping[str, Any] | None = None,
                   kpi: tuple = ()) -> dict[str, Any]:
    """The page as styled text runs, what a text display of this size shows."""
    from ttywall.render.layout import render_page

    store = _PreviewStore(ctx.store, {"preview": page_doc})
    if messages is None:  # an editor preview: the ``messages`` box lists every active message (no banner)
        messages = tuple(ctx.store.messages.active())
    profile = T.apply_profile(LINUX, theme)
    cfg = ctx.config_getter()
    hdr = {"clock": cfg.header_clock, "date": cfg.header_date, "seconds": cfg.header_seconds,
           "spinner": cfg.header_spinner, **(header or {})}  # #11: a dashboard's header overrides
    info = HeaderInfo(display_id=name, page_name=page_name, page_index=page_index, page_count=page_count,
                      now=float(int(ctx.store.clock())), timezone=cfg.timezone, time_format=cfg.time_format,
                      header_clock=hdr["clock"], header_date=hdr["date"], header_seconds=hdr["seconds"],
                      header_spinner=hdr["spinner"], connected_since=None,
                      rotating=rotating, camera_tiles=True, banner=banner, messages=messages, kpi=kpi)
    grid: Grid = render_page(store, "preview", cols, rows, profile, 0, info)  # type: ignore[arg-type]
    remap = theme.remap()
    grid = T.recolour(grid, remap)
    return {"cols": cols, "rows": rows, "lines": grid_runs(grid), "palette": list(theme.palette),
            "theme": theme.id}


def _theme_arg(ctx, body: dict[str, Any]) -> T.Theme:
    if isinstance(body.get("theme_doc"), dict):  # an unsaved theme
        try:
            return T.theme_from_doc("preview", body["theme_doc"])
        except T.ThemeError as e:
            raise ApiError(422, "invalid", str(e)) from None
    name = body.get("theme")
    if name is not None and not isinstance(name, str):
        raise ApiError(422, "invalid", "theme is a name")
    return T.resolve(name, ctx.config_getter().themes)


def _page_arg(ctx, body: dict[str, Any], request: web.Request | None = None) -> dict[str, Any]:
    doc = body.get("page")
    if isinstance(doc, str):  # a stored page by name
        row = ctx.settings.get_object("pages", doc)
        cfg = ctx.config_getter()
        got = row.doc if row else cfg.pages.get(doc)
        if got is None:
            raise ApiError(404, "not_found", "no such page")
        return dict(got)
    if not isinstance(doc, dict):
        raise ApiError(400, "bad_request", 'send {"page": {...} or "<name>", "cols": 240, "rows": 67, "theme": ...}')
    from ttywall.config import validate_dict
    from ttywall.render.qrwidget import web_ref_errors

    pid = body.get("page_id")  # the stored page the editor is working on: its stored passwords show in the preview
    bad = web_ref_errors({pid if isinstance(pid, str) else "preview": doc}, _known_pages(ctx), _owned(ctx, request))  # a preview reads the file: same rule as saving
    if bad:
        raise ApiError(422, "invalid", "; ".join(bad)[:400])
    try:
        validate_dict({"pages": {"preview": doc}})
        grid = doc.get("grid") or {}
        gc, gr = grid.get("cols", 12), grid.get("rows", 12)
        for i, b in enumerate(doc.get("boxes") or []):
            x, y, w, h = b["at"]
            if w < 1 or h < 1 or x + w > gc or y + h > gr:
                raise ConfigError(f"boxes.{i}.at: outside the {gc}x{gr} grid or empty")
    except ConfigError as e:
        raise ApiError(422, "invalid", str(e)[:400]) from None
    return doc


def _kpi_arg(body: dict[str, Any]) -> tuple:
    """The unsaved KPI strip (#11) of a preview, checked as a dashboard's is."""
    cells = body.get("kpi")
    if cells is None:
        return ()
    from ttywall.config import validate_dict

    try:
        validate_dict({"dashboards": {"preview": {"pages": ["preview"], "kpi": cells}}})
    except ConfigError as e:
        raise ApiError(422, "invalid", str(e)[:400]) from None
    return tuple(cells)


def _preview_service(ctx):
    from ttywall.web import gfxpreview

    if ctx.preview is None:
        ctx.preview = gfxpreview.PreviewService()
    return ctx.preview


def _screen_arg(ctx, body: dict[str, Any]):
    """The graphics screen asked for: a display's (what its client reported) or ``width`` x ``height`` pixels."""
    from ttywall.web import gfxpreview as G

    did = body.get("display")
    if did is None:
        w, h = body.get("width", 1920), body.get("height", 1080)
        cell = grid = None
        font, caps = "", {}
    else:
        v = ctx.registry.get(str(did)) if ctx.registry is not None else None
        row = ctx.displays.get(str(did))
        hello = row.hello if row is not None else {}
        gfx = getattr(v, "gfx", None) or hello.get("gfx")
        if not isinstance(gfx, dict):
            raise ApiError(404, "not_found", "that display has not reported a framebuffer: choose a screen size")
        w, h = gfx.get("w"), gfx.get("h")
        if gfx.get("rotate") in (1, 3):  # a console turned on its side: the picture is as seen
            w, h = h, w
        if v is not None:
            cols, rows, font = v.cols, v.rows, v.status.get("font") or v.font
        else:
            cols, rows, font = hello.get("cols"), hello.get("rows"), hello.get("font") or ""
        cell = tuple(gfx["cell"]) if gfx.get("cell") else None
        grid = (cols, rows) if cols and rows else None
        # what its client can show: an older client has no pixel boxes on a rotated console, or no true-colour scenes
        caps = {"layer": bool(gfx.get("layer")), "truecolour": bool(gfx.get("tc")) or len(gfx.get("enc", ())) > 1}
    (mw, mh), (xw, xh) = G.MIN_SIZE, G.MAX_SIZE
    if isinstance(w, bool) or isinstance(h, bool) or not isinstance(w, int) or not isinstance(h, int) \
            or not (mw <= w <= xw and mh <= h <= xh):
        raise ApiError(422, "invalid", f"size: width {mw}-{xw}, height {mh}-{xh} pixels")
    return G.screen_of(w, h, cell, grid, font, **caps)


def _graphics_options(ctx, page: dict[str, Any]) -> None:
    """The scene's own checks (the same ones a display applies): a bad value is a 422 here, not a text picture."""
    from ttywall.core import clockopts, pagescenes, weatheropts

    g = page.get("graphics")
    if not isinstance(g, dict):
        return
    tz = ctx.config_getter().timezone
    check = {"clock": clockopts.normalise, "weather": weatheropts.normalise}.get(g.get("scene"))
    if check is None and g.get("scene") in pagescenes.PAGE_SCENES:
        check = pagescenes.normalise
    if check is None:
        return
    try:
        check(g, tz)
    except ValueError as e:
        raise ApiError(422, "invalid", str(e)[:300]) from None


async def _picture(request: web.Request, page: dict[str, Any], screen, theme: T.Theme, *, live: bool = False,
                   cache: bool = True, kind: str = "page") -> dict[str, Any]:
    """The graphics picture of ``page`` through the session's queue and the cache (web/gfxpreview.py)."""
    from ttywall.web import gfxpreview as G

    ctx = request.app[CTX]
    service = _preview_service(ctx)
    p = request[PRINCIPAL]
    session = p.session_hash or f"{p.kind}:{p.name}"
    hub = getattr(ctx.registry, "cameras", None)
    cfg = ctx.config_getter()
    key = None
    if cache and not live:
        key = G.cache_key(page, screen, theme, (getattr(ctx.store, "_version", 0), id(cfg)))

    async def draw() -> dict[str, Any]:
        out = service.cached(key) if key else None
        if out is None:
            store = _PreviewStore(ctx.store, {G.PREVIEW_PAGE: page})
            out = await G.render(store, cfg, page, screen, theme, cameras=hub, live=live, clock=time.time)
            if key:
                service.keep(key, out)
        return out

    try:
        return await service.turn(session, kind, draw)
    except G.Superseded:
        raise ApiError(409, "superseded", "a newer preview was asked for") from None
    except RuntimeError as e:
        raise ApiError(503, "unavailable", str(e)[:200]) from None


@require("admin")
async def preview(request: web.Request) -> web.Response:
    """A page as a display shows it: text runs; with ``"mode": "graphics"`` also the picture a graphics display of
    that screen shows (#243). ``"kpi": [cells]`` draws the page under that KPI strip (#11, the dashboard editor).
    Camera pictures are placeholders unless ``"cameras": "live"`` is asked for by a
    signed-in administrator."""
    ctx = request.app[CTX]
    body = await read_json(request)
    mode = body.get("mode", "text")
    if mode not in ("text", "graphics"):
        raise ApiError(422, "invalid", "mode: text or graphics")
    screen = _screen_arg(ctx, body) if mode == "graphics" else None
    cols, rows = (screen.cols, screen.rows) if screen is not None else _size(body, ctx)
    page = _page_arg(ctx, body, request)
    kpi = _kpi_arg(body)
    pid = body.get("page_id")
    pend = _pending(request).values(_pending_owner(request), pid) if isinstance(pid, str) \
        and ctx.settings.get_object("pages", pid) is None else {}  # a page not saved yet draws its qr with the typed password
    from ttywall.render import qrwidget

    theme = _theme_arg(ctx, body)
    tok = qrwidget.preview_pending(pend)
    try:
        out = render_preview(ctx, page, cols, rows, theme, kpi=kpi)
        if screen is not None:
            _graphics_options(ctx, page)
            # an API token never gets camera pictures: only a person signed in (and, here, an administrator)
            live = body.get("cameras") == "live" and request[PRINCIPAL].kind == "session"
            out.update(await _picture(request, page, screen, theme, live=live, cache=not pend))
    finally:
        qrwidget.reset_preview_pending(tok)
    out["layout_problems"] = PL.problems(page)  # a preview still draws an overlapping page; saving refuses it
    out["area"] = [0, 1, cols, max(0, rows - 2)]  # the cells the page's grid is spread over (x, y, w, h)
    return web.json_response(out)


@require("read")
async def view(request: web.Request) -> web.Response:
    """Issue #10: a stored dashboard or page as the text mirror draws it, for the read-only browser view (any signed-in
    user). ``?dashboard=NAME`` (or ``?page=NAME``), ``&index=N`` (the page of the dashboard), ``&cols=&rows=``, ``&theme=``.
    The answer carries the dashboard's page list and timing so the browser can rotate like a display."""
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    q = request.query
    try:
        cols, rows = int(q.get("cols", 240)), int(q.get("rows", 67))
        index = int(q.get("index", 0))
    except ValueError:
        raise ApiError(400, "bad_request", "cols, rows and index are numbers") from None
    cols, rows = _size({"cols": cols, "rows": rows}, ctx)
    dash = None
    if q.get("dashboard"):
        dash = cfg.dashboards.get(q["dashboard"])
        if dash is None:
            raise ApiError(404, "not_found", "no such dashboard")
        names = list(dash.pages)
    elif q.get("page"):
        names = [q["page"]]
    else:
        raise ApiError(400, "bad_request", "give ?dashboard=NAME or ?page=NAME")
    if not names:
        raise ApiError(404, "not_found", "that dashboard has no pages")
    name = names[index % len(names)]
    page = _page_arg(ctx, {"page": name})
    theme = T.resolve(q.get("theme") or (dash.theme if dash else None) or cfg.theme, cfg.themes)
    # the header names the page (not "PREVIEW"); the status line names what is open: "display browser"
    # the message board (#130): what every display showing this dashboard gets (messages for all displays and for the
    # dashboard; one display's own messages show only in that display's view), steady (a browser tab never flashes)
    from ttywall.core.messages import banner_for

    now = ctx.store.clock()
    msgs = tuple(m for m in ctx.store.messages.active(now) if m.matches("", dash.id if dash else None))
    out = render_preview(ctx, page, cols, rows, theme, name="browser", page_name=name, page_index=index % len(names),
                         page_count=len(names), rotating=bool(dash and dash.every),
                         banner=banner_for(list(msgs), now, flash_ok=False), messages=msgs,
                         header=dash.header if dash else None, kpi=dash.kpi if dash else ())
    rot = list(dash.rotation_pages()) if dash else []
    out.update(page=name, index=index % len(names), pages=names,
               dwell=[dash.dwell_for(n) if (dash and n in rot) else 0 for n in names] if dash else [0],
               dashboard=dash.id if dash else None,
               theme_names=cfg.theme_names())
    return web.json_response(out)


@require("admin")
async def layout_op(request: web.Request) -> web.Response:
    """The layout rules of the page editor, decided here (``cols``/``rows`` or ``display`` = the preview size the sizes are
    converted for, default the 160x45 reference):

    - ``{"op": "add", "page": {...}, "widget": "problems"}`` -> ``{"box": {widget, at}}``: the first free space.
    - ``{"op": "arrange", "page": {...}, "sizes": "keep" | "natural" | "fill"}`` -> ``{"at": [[x, y, w, h], ...],
      "leftover": cells}`` for every box, in order (``keep`` lays all boxes out anew to fill the page, ``natural``
      gives every box its widget's preferred size and packs them, ``fill`` grows those into the free space up to the
      widget's maximum).
    - ``{"op": "fill", "page": {...}}``: grow the boxes into the free cells next to them.
    - ``{"op": "pack", "page": {...}}`` -> ``{"at": [...]}``: every box floats up once (gravity on demand).
    - ``{"op": "move", "page": {...}, "index": 2, "at": [x, y, w, h], "gravity": false, "direction": "auto", "edge": "se"}`` ->
      ``{"at": [...]}``: box 2 moved or resized to ``at``; boxes in the way are pushed (cascading), on a full page a resize
      takes space from the neighbour on the dragged ``edge`` and a move trades places, with ``gravity: true`` every box floats up (default off: a box stays where it is dropped). 422 when the push would leave the grid or ``at`` is below the minimum size.
    - ``{"op": "fit", "page": {...}, "index": 2}``: box 2 at its widget's preferred size, neighbours pushed."""
    ctx = request.app[CTX]
    body = await read_json(request)
    doc, op = body.get("page"), body.get("op")
    if not isinstance(doc, dict) or op not in ("add", "arrange", "fill", "pack", "move", "fit"):
        raise ApiError(400, "bad_request", 'send {"op": "add" | "arrange" | "fill" | "pack" | "move" | "fit", "page": {...}, ...}')
    if isinstance(doc.get("boxes"), list) and len(doc["boxes"]) > PL.MAX_BOXES:
        raise ApiError(422, "invalid", f"boxes: at most {PL.MAX_BOXES}")
    ref = None
    if "cols" in body or "rows" in body or "display" in body:
        cols, rows = _size(body, ctx)
        ref = (cols, max(1, rows - 2))
    hints = widget_hints(ctx)
    try:
        if op == "add":
            widget = body.get("widget")
            if not isinstance(widget, str) or not widget or len(widget) > 80:
                raise PL.LayoutError("widget: the name of a widget")
            return web.json_response({"box": {"widget": widget, "at": PL.first_free(doc, widget, hints, ref)}})
        if op in ("move", "fit"):
            i = body.get("index")
            if not isinstance(i, int) or isinstance(i, bool):
                raise PL.LayoutError("index: the number of the box")
            gravity = body.get("gravity", False) is True
            if op == "fit":
                return web.json_response({"at": PL.fit_box(doc, i, hints, ref, gravity)})
            direction = body.get("direction", "auto")
            if direction not in ("auto", "down", "right", "left", "up"):
                raise PL.LayoutError("direction: auto, down, right, left or up")
            edge = body.get("edge", "")
            if not isinstance(edge, str) or len(edge) > 2 or set(edge) - set("nsew"):
                raise PL.LayoutError("edge: the dragged edges of a resize, any of n, s, e, w")
            return web.json_response({"at": PL.push(doc, i, body.get("at"), gravity=gravity, direction=direction,
                                                    hints=hints, ref=ref, edge=edge)})
        if op == "pack":
            return web.json_response({"at": PL.pack_up(doc)})
        if op == "fill":
            return web.json_response({"at": PL.fill_gaps(doc, hints, ref)})
        mode = body.get("sizes", "keep")
        if mode == "keep":
            at = PL.arrange(doc, hints, ref)
            gc, gr = PL.grid_of(doc)
            return web.json_response({"at": at, "leftover": gc * gr - sum(a[2] * a[3] for a in at)})
        if mode not in ("natural", "fill"):
            raise PL.LayoutError("sizes: keep, natural or fill")
        at, left = (PL.natural if mode == "natural" else PL.natural_fill)(doc, hints, ref, content_sizes(ctx, doc, ref))
        return web.json_response({"at": at, "leftover": left})
    except PL.LayoutError as e:
        raise ApiError(422, "invalid", str(e)) from None


@require("admin")
async def theme_preview(request: web.Request) -> web.Response:
    """A theme (saved by name, or an unsaved document) drawn on the first page, or the page sent."""
    ctx = request.app[CTX]
    body = await read_json(request)
    cols, rows = _size(body, ctx)
    if "page" not in body:
        pages = ctx.config_getter().pages
        body = {**body, "page": next(iter(pages), None) or {"grid": {"cols": 1, "rows": 1},
                                                             "boxes": [{"widget": "problems", "at": [0, 0, 1, 1]}]}}
    page = _page_arg(ctx, body, request)
    return web.json_response(render_preview(ctx, page, cols, rows, _theme_arg(ctx, body)))


# ---- schedules: what every property of a display is, and why ------------------------------------------


@require("admin")
async def schedules_status(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    eng = ctx.schedule_engine
    if eng is None:  # explaining needs no running loop
        from ttywall.core.schedules import ScheduleEngine

        eng = ScheduleEngine(ctx.store, ctx.controller, ctx.config_getter, ctx.store.clock)
    return web.json_response({"timezone": cfg.timezone, "now": ctx.store.clock(),
                              "displays": [eng.explain(d, ctx.store.clock()) for d in cfg.displays]})


# ---- fonts (17.4) ------------------------------------------------------------------------------------


# resolutions a pixel size is snapped to when it is within one cell of them (a 67-row console at 8x16 is 1072
# pixels high on a 1080p panel: the cells do not divide the panel evenly)
_STANDARD = ((1920, 1080), (1280, 720), (3840, 2160), (2560, 1440), (1600, 900), (1366, 768), (1280, 1024),
             (1024, 768), (1680, 1050), (1920, 1200), (2560, 1600), (800, 600), (1280, 800))


def snap_resolution(pixels: tuple[int, int], cell: tuple[int, int]) -> tuple[int, int]:
    for w, h in _STANDARD:
        if 0 <= w - pixels[0] < cell[0] and 0 <= h - pixels[1] < cell[1]:
            return w, h
    return pixels


def font_options(hello: dict[str, Any], status: dict[str, Any], cols: int | None, rows: int | None) -> dict[str, Any]:
    """What the Displays page offers for a display: only the fonts the device reported, each with the grid that
    results at the display's resolution (worked out from the current grid and font)."""
    current = status.get("font") or hello.get("font") or ""
    fonts = [f for f in (hello.get("fonts") or []) if isinstance(f, str) and FONT_NAME.match(f)]
    cols = status.get("cols") or cols
    rows = status.get("rows") or rows
    cell = font_cell(current)
    assumed = cell is None  # a device that has not said which font it runs: the default 8x16 (17.4 table)
    cell = cell or (8, 16)
    pixels = snap_resolution((cols * cell[0], rows * cell[1]), cell) if cols and rows else None
    opts = []
    for f in fonts:
        g = grid_for_font(pixels, f) if pixels else None
        opts.append({"file": f, "cell": list(font_cell(f) or []) or None, "grid": list(g) if g else None,
                     "grids": FP.grids(font_cell(f) or FP.DEFAULT_CELL), "preview_exact": FP.is_exact(f)})
    return {"current": current, "options": opts, "pixels": list(pixels) if pixels else None, "assumed": assumed,
            "can_change": "font" in (hello.get("caps") or [])}


@require("admin")
async def clock_preview(request: web.Request) -> web.Response:
    """#164: the studio clock picture for the page editor's clock form, now, as a data URL (``{"graphics": {...},
    "width": 640}``; 16:9): the graphics preview of a page that is only that clock."""
    from ttywall.web import gfxpreview as G

    ctx = request.app[CTX]
    body = await read_json(request)
    g = body.get("graphics")
    if not isinstance(g, dict):
        raise ApiError(400, "bad_request", 'send {"graphics": {"scene": "clock", ...}, "width": 640}')
    page = {"grid": {"cols": 1, "rows": 1}, "boxes": [], "graphics": {**g, "scene": "clock"}}
    _graphics_options(ctx, page)
    try:
        w = min(1280, max(160, int(body.get("width") or 640)))
    except (TypeError, ValueError):
        raise ApiError(400, "bad_request", "width: a number of pixels") from None
    out = await _picture(request, page, G.screen_of(w, w * 9 // 16), T.resolve(ctx.config_getter().theme,
                                                                              ctx.config_getter().themes),
                         kind="clock")
    return web.json_response({"png": out["image"], "width": w, "height": w * 9 // 16})


@require("admin")
async def template_preview(request: web.Request) -> web.Response:
    """#200: the filled text of a ``template`` box for the page editor, now, from the live state (``{"text": "..."}``;
    read-only, nothing is stored). Answers the result, the lines and the mistakes of each placeholder."""
    from ttywall.core import template as T

    ctx = request.app[CTX]
    body = await read_json(request)
    text = body.get("text")
    if not isinstance(text, str) or len(text) > 2000:
        raise ApiError(400, "bad_request", 'send {"text": "..."} (at most 2000 characters)')
    res = T.render(text, ctx.store, ctx.store.clock())
    return web.json_response({"text": res.text, "lines": res.text.split("\n"), "errors": res.errors,
                              "syntax": T.check(text), "sources": sorted(res.sources)})


@require("read")
async def font_preview(request: web.Request) -> web.Response:
    """Issue #146: a sample dashboard drawn on the cell grid of a console font, as a PNG (``?theme=NAME``)."""
    ctx = request.app[CTX]
    name = request.match_info["name"]
    cell = font_cell(name) if FONT_NAME.match(name) else None
    if cell is None:
        raise ApiError(404, "not_found", "no such console font")
    theme = T.resolve(request.query.get("theme") or None, ctx.config_getter().themes)
    try:
        png = FP.render_png(name, theme)
    except ImportError:
        raise ApiError(503, "unavailable", "previews need Pillow") from None
    exact = FP.is_exact(name)
    return web.Response(body=png, content_type="image/png", headers={
        "Cache-Control": "private, max-age=3600",
        "X-Preview": "exact; bundled PSF" if exact else "approximation; letters from DejaVu Sans Mono",
        "X-Cell": f"{cell[0]}x{cell[1]}", "X-Sample-Grid": f"{FP.SAMPLE_COLS}x{FP.SAMPLE_ROWS}"})


SAVER_PREVIEW_SECONDS = 2.0  # at most, for all of them
SAVER_PREVIEW_TICKS = 60  # ticks run before the picture is drawn, so streams and stars have spread over the area


@require("admin")
async def screensaver_preview(request: web.Request) -> web.Response:
    """A screensaver drawn as the display would show it (#537): ``style`` (a saver name or ``page:<name>``), size (``cols``/``rows`` or
    ``display``), optional ``theme``. Server-rendered cells, the same code as the display; nothing is sent anywhere.
    ``pixel`` is set for a display (or ``mode``) in graphics mode that draws this saver itself, see ``_pixel_picture``."""
    from ttywall.core import screensaver as ss
    from ttywall.render import savers

    ctx = request.app[CTX]
    body = await read_json(request)
    style = body.get("style")
    pages = ss.page_styles(ctx.config_getter().pages)
    if style not in ss.available() and style not in pages:
        raise ApiError(422, "invalid", "style is one of: " + ", ".join(ss.available() + pages))
    cols, rows = _size(body, ctx)
    if cols < savers.Saver.min_size[0] or rows < savers.Saver.min_size[1] + 1:
        raise ApiError(422, "invalid", f"a screensaver needs at least {savers.Saver.min_size[0]}x{savers.Saver.min_size[1] + 1}")
    if body.get("theme") is None and body.get("theme_doc") is None and body.get("display") is not None:
        from ttywall.core.dashboards import effective_theme_name  # no theme asked for: the display's own, as it shows

        did = str(body["display"])
        theme = T.resolve(effective_theme_name(ctx.config_getter(), ctx.store.display_state(did), did),
                          ctx.config_getter().themes)
    else:
        theme = _theme_arg(ctx, body)
    profile = T.apply_profile(LINUX, theme)
    if style in pages:  # a page as screensaver (#905): its text version with the status line; no pictures are fetched
        return _page_saver_preview(ctx, body, style, cols, rows, theme, profile)
    density = 1.0
    saved: dict = {}
    if body.get("display") is not None:  # the display's byte budget thins the saver there: show it as it will look
        did = str(body["display"])
        cfg_ss = ss.settings(ctx.config_getter(), did, ctx.store.display_state(did))
        density, saved = savers.density_for(cfg_ss.max_kbytes, ss.DEFAULT_KBYTES), cfg_ss.options
    if body.get("options") is not None:  # the form's values, not saved yet
        if not isinstance(body["options"], dict):
            raise ApiError(422, "invalid", "options is an object: option name to value", field="options")
        options, wrong = ss.option_values(style, body["options"])
        if wrong:
            raise ApiError(422, "invalid", "; ".join(wrong), field="options")
    else:
        options = ss.option_values(style, saved.get(style))[0]
    try:  # an external saver is code of the operator's: it may raise or be too slow
        saver = savers.make(style, cols, rows - 1, profile.glyphs, seed=7, density=density, label=str(body.get("display") or ""),
                            options=options)
        end = time.monotonic() + SAVER_PREVIEW_SECONDS
        for _ in range(SAVER_PREVIEW_TICKS):
            saver.step()
            if time.monotonic() > end:  # this runs in the server's event loop
                raise TimeoutError("too slow")
        grid = Grid(cols, rows)
        cfg = ctx.config_getter()
        from ttywall.render import widgets as W

        t = ctx.store.clock()
        saver.clock_text = W.format_hhmm(t, cfg.timezone, cfg.time_format)
        saver.date_text = W.format_date(t, cfg.timezone)
        saver.draw(grid, 1)
        savers.status_row(grid, 0, 0, f"{W.format_hhmm(t, cfg.timezone, cfg.time_format)}  all clear since {W.format_hhmm(t, cfg.timezone, cfg.time_format)}")
    except Exception as e:  # noqa: BLE001
        log.warning("screensaver preview of %s failed: %s", style, e)
        raise ApiError(422, "invalid", f"the screensaver {style} failed; see the server log") from None
    grid = T.recolour(grid, theme.remap())
    return web.json_response({"cols": cols, "rows": rows, "lines": grid_runs(grid), "palette": list(theme.palette),
                              "theme": theme.id, "style": style, "pixel": _pixel_picture(ctx, body, style, theme)})


def _page_saver_preview(ctx: Any, body: dict, style: str, cols: int, rows: int, theme: Any, profile: Any) -> web.Response:
    from ttywall.core import screensaver as ss
    from ttywall.render import savers
    from ttywall.render import widgets as W
    from ttywall.render.info import HeaderInfo
    from ttywall.render.layout import render_page

    cfg = ctx.config_getter()
    name, t = ss.page_of(style), ctx.store.clock()
    info = HeaderInfo(display_id=str(body.get("display") or ""), page_name=name, page_index=0, page_count=1, now=float(int(t)),
                      timezone=cfg.timezone, time_format=cfg.time_format)
    grid = render_page(ctx.store, name, cols, rows, profile, 0, info).copy()
    line = Grid(cols, 1)
    clock = W.format_hhmm(t, cfg.timezone, cfg.time_format)
    savers.status_row(line, 0, 0, f"{clock}  all clear since {clock}")
    grid.cp[:cols], grid.fg[:cols], grid.bg[:cols], grid.attrs[:cols] = line.cp, line.fg, line.bg, line.attrs
    grid = T.recolour(grid, theme.remap())
    return web.json_response({"cols": cols, "rows": rows, "lines": grid_runs(grid), "palette": list(theme.palette),
                              "theme": theme.id, "style": style, "pixel": None})


def _pixel_picture(ctx: Any, body: dict, style: str, theme: Any) -> dict | None:
    """The picture of what a display in graphics mode draws instead of the text (#89): a still made beforehand by the
    display client's own code (scripts/gfx-screenshots.py --savers-only), so the server runs none of it here. Only
    built-in themes have one (``exact`` false: another theme, shown in the default colours). None: the display shows
    the text version."""
    from ttywall.core import dashboards
    from ttywall.core import screensaver as ss

    did = None if body.get("display") is None else str(body["display"])
    mode = body.get("mode")
    if mode not in (None, "text", "graphics"):
        raise ApiError(422, "invalid", "mode: text or graphics", field="mode")
    if did is not None:
        cfg, state = ctx.config_getter(), ctx.store.display_state(did)
        mode = mode or dashboards.effective_mode(cfg, state, did)
    if mode != "graphics" or style not in ss.PIXEL_SAVERS:
        return None
    if did is not None:
        known = ctx.registry.client_savers(did) if hasattr(ctx.registry, "client_savers") else None
        if known is not None and style not in known:    # connected, with a client that cannot draw it
            return None
    theme = T.for_saver(theme)      # a light theme's colours cannot be seen on black
    exact = theme is T.DEFAULT or (body.get("theme_doc") is None and theme.builtin)
    name = theme.id if exact else T.DEFAULT.id
    if did is not None and dashboards.effective_look(cfg, state, did).red:
        name, exact = "red", True
    return {"src": f"static/savers/{style}-{name}.webp", "exact": exact}


def add_routes(app: web.Application, prefix: str) -> None:
    r = app.router
    for kind in ("dashboards", "schedules"):
        r.add_get(f"{prefix}/{kind}", _list(kind))
    r.add_put(prefix + "/pages/{id}", _put("pages"))
    r.add_post(prefix + "/pages/delete", pages_delete)
    r.add_put(prefix + "/pages/{id}/secrets/{name}", page_secret_put)
    r.add_delete(prefix + "/pages/{id}/secrets/{name}", page_secret_delete)
    r.add_post(prefix + "/pages/{id}/pending-secrets/move", page_secrets_move)
    r.add_post(prefix + "/pages/{id}/rename", page_rename)
    r.add_delete(prefix + "/pages/{id}", _delete("pages"))
    r.add_put(prefix + "/dashboards/{id}", _put("dashboards"))
    r.add_delete(prefix + "/dashboards/{id}", _delete("dashboards"))
    r.add_get(prefix + "/themes", themes_list)
    r.add_put(prefix + "/themes/{id}", _put("themes"))
    r.add_delete(prefix + "/themes/{id}", _delete("themes"))
    r.add_put(prefix + "/schedules/{id}", _put("schedules"))
    r.add_delete(prefix + "/schedules/{id}", _delete("schedules"))
    r.add_get(prefix + "/schedules/status", schedules_status)
    r.add_get(prefix + "/widgets", widgets_list)
    r.add_get(prefix + "/fonts/{name}/preview.png", font_preview)
    r.add_get(prefix + "/view", view)
    r.add_post(prefix + "/pages/preview", preview)
    r.add_post(prefix + "/pages/clock-preview", clock_preview)
    r.add_post(prefix + "/pages/template-preview", template_preview)
    r.add_post(prefix + "/pages/layout", layout_op)
    r.add_post(prefix + "/themes/preview", theme_preview)
    r.add_post(prefix + "/screensaver/preview", screensaver_preview)
