"""``/api/v1/walls``: video walls (#134): what each wall is made of and what it shows, a preview of the whole wall for
the editor, and the wall commands (screen, page, identify). The walls themselves are saved with
``PUT /api/v1/settings/walls`` (admin), like any settings section."""
from __future__ import annotations

from typing import Any

from aiohttp import web

from ttywall.config import ConfigError, validate_dict
from ttywall.control.controller import command_source
from ttywall.control.mqtt import wall_page_options
from ttywall.core import walls as W
from ttywall.web.api_layout import PREVIEW_MAX_COLS, PREVIEW_MAX_ROWS, _page_arg, _theme_arg, render_preview
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX

DEFAULT_SIZE = (160, 45)  # a member that never reported a size, in the preview
COMMANDS = ("screen", "page", "next_page", "prev_page", "rotate", "identify")


def _known_size(ctx, display: str) -> tuple[int, int, bool] | None:
    """(cols, rows, connected): the live size, else the size the display last reported, else None."""
    v = ctx.registry.get(display) if ctx.registry is not None else None
    if v is not None:
        return v.cols, v.rows, True
    row = ctx.displays.get(display)
    if row is not None and "cols" in row.hello:
        return int(row.hello["cols"]), int(row.hello["rows"]), False
    return None


def _plan(ctx, wall: W.Wall) -> dict[str, Any]:
    """The combined canvas and each member's place. A column or row without a known size takes the largest known one
    (the same rule as on the displays); with none known at all, every member counts as 160x45."""
    known = {d: k for d in wall.members() if (k := _known_size(ctx, d)) is not None}
    sizes = {d: (k[0], k[1]) for d, k in known.items()} or {d: DEFAULT_SIZE for d in wall.members()}
    lay = W.layout(wall, sizes)
    assert lay is not None
    xs = sorted({x for x, _ in lay.origin.values()})
    ys = sorted({y for _, y in lay.origin.values()})
    members = []
    for d in wall.members():
        x, y = lay.origin[d]
        nx = next((v for v in xs if v > x), lay.cols + wall.bezel_cols)
        ny = next((v for v in ys if v > y), lay.rows + wall.bezel_rows)
        members.append({"id": d, "x": x, "y": y, "cols": nx - wall.bezel_cols - x, "rows": ny - wall.bezel_rows - y,
                        "connected": bool(known.get(d, (0, 0, False))[2])})
    return {"cols": lay.cols, "rows": lay.rows, "members": members}


def _shown_page(ctx, wall: W.Wall) -> str | None:
    cfg = ctx.config_getter()
    if wall.page:
        return wall.page
    for d in wall.members():
        v = ctx.registry.get(d) if ctx.registry is not None else None
        if v is not None:
            return v.page if v.page in cfg.pages else None
    pages = cfg.page_names_for(wall.lead)
    page = ctx.store.display_state(wall.lead).get("page")
    return page if page in cfg.pages else (pages[0] if pages else None)


def wall_docs(ctx) -> list[dict[str, Any]]:
    cfg = ctx.config_getter()
    out = []
    for w in cfg.walls.values():
        plan = _plan(ctx, w)
        live = [m for m in plan["members"] if m["connected"]]
        out.append({"id": w.id, "grid": [list(r) for r in w.grid], "page": w.page, "enabled": w.enabled,
                    "bezel": {"cols": w.bezel_cols, "rows": w.bezel_rows}, "lead": w.lead,
                    "shown_page": _shown_page(ctx, w), "pages": wall_page_options(cfg, w),
                    "connected": len(live), "size": {"cols": plan["cols"], "rows": plan["rows"]} if live else None,
                    "members": plan["members"]})
    return out


@require("read")
async def walls(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    return web.json_response({"walls": wall_docs(ctx), "displays": sorted(cfg.displays), "pages": list(cfg.pages)})


@require("admin")
async def wall_preview(request: web.Request) -> web.Response:
    """The whole wall as one picture: ``{"wall": {"grid": [[...]], "page"?, "bezel"?}, "theme"?}`` (a wall not saved
    yet), or ``{"id": "<wall>"}`` for a saved one. Members that are not connected count with the size they last
    reported (else 160x45). The answer has the cells of the combined canvas and where every member's slice lies."""
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    body = await read_json(request)
    if isinstance(body.get("id"), str):
        wall = cfg.walls.get(body["id"])
        if wall is None:
            raise ApiError(404, "not_found", "no such wall")
    elif isinstance(body.get("wall"), dict):
        try:
            validate_dict({"walls": {"preview": body["wall"]}})
            wall = W.parse({"preview": body["wall"]}, cfg.displays, cfg.pages)["preview"]
        except (ConfigError, W.WallError) as e:
            raise ApiError(422, "invalid", str(e)[:400]) from None
    else:
        raise ApiError(400, "bad_request", 'send {"wall": {"grid": [["display"]]}} or {"id": "<wall>"}')
    plan = _plan(ctx, wall)
    if plan["cols"] > PREVIEW_MAX_COLS or plan["rows"] > PREVIEW_MAX_ROWS:
        raise ApiError(422, "invalid", f"the wall is {plan['cols']}x{plan['rows']} cells; the preview draws up to "
                                       f"{PREVIEW_MAX_COLS}x{PREVIEW_MAX_ROWS}")
    page = _shown_page(ctx, wall)
    if page is None:
        raise ApiError(409, "no_page", "no page to show: the wall has none and its lead shows none")
    out = render_preview(ctx, _page_arg(ctx, {"page": page}), plan["cols"], plan["rows"], _theme_arg(ctx, body),
                         name=wall.id if body.get("id") else "wall", page_name=page)
    out.update(page=page, members=plan["members"])
    return web.json_response(out)


@require("control")
async def wall_command(request: web.Request) -> web.Response:
    """``{"command": "screen", "on": true}``, ``"page"`` (+ ``"page": name``), ``"next_page"``, ``"prev_page"``,
    ``"rotate"`` (+ ``"on"``) or ``"identify"`` for every member of the wall. A wall with a fixed page refuses page
    and rotate commands (409)."""
    ctx, p = request.app[CTX], request[PRINCIPAL]
    wall = ctx.config_getter().walls.get(request.match_info["id"])
    if wall is None or not wall.enabled:
        raise ApiError(404, "not_found", "no such wall (or it is switched off)")
    body = await read_json(request)
    cmd = body.get("command")
    if cmd not in COMMANDS:
        raise ApiError(400, "bad_request", "command is one of: " + ", ".join(COMMANDS))
    value: Any = None
    if cmd in ("screen", "rotate"):
        if not isinstance(body.get("on"), bool):
            raise ApiError(400, "bad_request", 'send {"command": "%s", "on": true|false}' % cmd)
        value = body["on"]
    elif cmd == "page":
        value = body.get("page")
        if not isinstance(value, str) or value not in wall_page_options(ctx.config_getter(), wall):
            raise ApiError(422, "invalid", "page is one of the pages the wall can show")
    try:
        with command_source(f"{p.via} ({p.actor})"):
            ctx.controller.wall_command(wall, cmd, value)
    except ValueError as e:
        raise ApiError(409, "fixed_page", str(e)) from None
    ctx.settings.audit(p.actor, "wall_command", f"{wall.id}: {cmd}", ctx.auth.client_ip(request))
    return web.json_response({"ok": True})


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/walls", walls)
    app.router.add_post(prefix + "/walls/preview", wall_preview)
    app.router.add_post(prefix + "/walls/{id}/command", wall_command)
